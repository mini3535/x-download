from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import http.cookiejar
import ipaddress
import json
import re
import socket
import threading
import time
import urllib.parse
import urllib.request
import uuid
from http.client import HTTPException
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.background import BackgroundTask

from backend import engines
from backend.api_docs import RECORDING_BODY, URL_BODY
from backend.cookies import load_cookies, ytdlp_cookiefile
from backend.live_rooms import PublicMediaPage, RoomUnavailable, Variant, douyin_ref, douyin_streams, page_parser, prepare_formats, share_url
from backend.paths import DOWNLOAD_DIR
from backend.member_downloads import charge_download
from backend.sharing import require_grant, MAX_FILE_BYTES, MAX_RECORD_SECONDS, member, remember_media, shared, valid_live_source
from backend.wechat import channels_preview_response

router = APIRouter(tags=["直播与录制"])
_executor = concurrent.futures.ThreadPoolExecutor(max_workers=2)
_parse_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1 if shared() else 3)
_record_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1 if shared() else 2)
_recordings: dict[str, dict[str, Any]] = {}
_recordings_lock = threading.RLock()
_RECORDINGS_DIR = DOWNLOAD_DIR / "live"
_recent_results: dict[tuple[int, str], tuple[float, dict]] = {}


def _platform_name(url: str) -> str:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    labels = {
        "douyin.com": "抖音",
        "iesdouyin.com": "抖音",
        "webcast.amemv.com": "抖音",
        "bilibili.com": "哔哩哔哩",
        "huya.com": "虎牙",
        "douyu.com": "斗鱼",
        "kuaishou.com": "快手",
        "tiktok.com": "TikTok",
        "twitch.tv": "Twitch",
        "youtube.com": "YouTube",
        "youtu.be": "YouTube",
        "weixin.qq.com": "微信视频号",
        "twitcasting.tv": "TwitCasting",
        "bigo.tv": "BIGO LIVE",
        "sooplive.co.kr": "SOOP",
        "dailymotion.com": "Dailymotion",
        "chzzk.naver.com": "CHZZK",
        "x.com": "X",
        "twitter.com": "X",
        "instagram.com": "Instagram",
        "facebook.com": "Facebook",
        "kick.com": "Kick",
    }
    for suffix, label in labels.items():
        if host == suffix or host.endswith("." + suffix):
            return label
    return host.removeprefix("www.") or "直播"


_PROXY_DNS_RANGE = ipaddress.ip_network("198.18.0.0/15")


def _uses_local_dns_proxy(scheme: str, host: str) -> bool:
    # Some local proxies resolve hostnames to synthetic addresses and use the
    # original hostname for the upstream request. Never allow literal IPs here.
    if "." not in host or not re.fullmatch(r"[a-z0-9.-]+\.[a-z][a-z0-9-]+", host):
        return False
    proxy = urllib.parse.urlsplit(urllib.request.getproxies().get(scheme, ""))
    return (
        proxy.scheme in {"http", "https"}
        and proxy.hostname in {"127.0.0.1", "localhost", "::1"}
        and not urllib.request.proxy_bypass(host)
    )


def _validate_remote_url(url: str) -> None:
    if any(char.isspace() or ord(char) < 32 for char in url):
        raise ValueError("请输入单个直播链接，链接中不能含空格或换行")
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in {"http", "https"} or not host:
        raise ValueError("请输入有效的直播间 HTTP(S) 链接")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("直播链接不能包含内嵌用户名或密码")
    if shared() and (parsed.port not in (None, 80, 443) or chr(92) in url):
        raise ValueError('请使用标准端口的媒体链接。')
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise ValueError("不能解析本机或内网地址")
    try:
        addresses = {ipaddress.ip_address(host)}
    except ValueError:
        try:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            addresses = {
                ipaddress.ip_address(record[4][0])
                for record in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            }
        except (OSError, ValueError) as error:
            raise ValueError("直播地址域名无法解析") from error
        if not shared() and addresses and all(ip in _PROXY_DNS_RANGE for ip in addresses) and _uses_local_dns_proxy(parsed.scheme, host):
            return
    if not addresses or any(not address.is_global or address.is_multicast for address in addresses):
        raise ValueError("不能请求本机、内网或保留网段地址")


def _stream_url(stream: Any) -> str:
    value = getattr(stream, "url", "")
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        return value
    to_url = getattr(stream, "to_url", None)
    if callable(to_url):
        try:
            value = to_url()
        except Exception:
            return ""
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            return value
    return ""


def _safe_media_headers(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    allowed = {"referer": "Referer", "user-agent": "User-Agent", "origin": "Origin"}
    return {
        allowed[str(name).lower()]: str(header_value)
        for name, header_value in value.items()
        if str(name).lower() in allowed and header_value
        and not any(char in str(header_value) for char in "\r\n")
    }


def _close_streamlink_session(session: Any) -> None:
    close = getattr(getattr(session, "http", None), "close", None)
    if callable(close):
        close()


def _new_streamlink_session():
    session = engines.streamlink.load().Streamlink()
    try:
        session.set_option("http-timeout", 10)
        session.set_option("stream-timeout", 12)
        if shared():
            session.set_option("ringbuffer-size", 4 * 1024 ** 2)
        http_session = getattr(session, "http", None)
        if http_session is not None:
            if cookiefile := ytdlp_cookiefile():
                jar = http.cookiejar.MozillaCookieJar(cookiefile)
                jar.load(ignore_discard=True, ignore_expires=True)
                now = time.time()
                for cookie in jar:
                    if cookie.expires not in (None, 0) and cookie.expires <= now:
                        continue
                    if cookie.expires == 0:
                        cookie.expires = None
                        cookie.discard = True
                    http_session.cookies.set_cookie(cookie)
            configured = load_cookies()
            for key, domain in (("douyin_cookie", ".douyin.com"), ("tiktok_cookie", ".tiktok.com")):
                cookie = SimpleCookie()
                cookie.load(configured.get(key) or "")
                for name, morsel in cookie.items():
                    http_session.cookies.set(name, morsel.value, domain=domain, path="/", secure=True)
        return session
    except Exception:
        _close_streamlink_session(session)
        raise


def _get_streams(session: Any, url: str, metadata: dict | None = None) -> dict[str, Any]:
    candidates = [url]
    path = urllib.parse.urlparse(url).path.lower()
    if path.endswith(".m3u8"):
        candidates.append("hls://" + url)
    elif path.endswith(".flv"):
        if metadata is not None:
            # The raw HTTP plugin accepts any URL, even an HTML error page.
            request = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
            with _safe_urlopen(request, timeout=10) as response:
                if response.read(3) != b"FLV":
                    raise RuntimeError("此地址未返回 FLV 媒体流")
                if response.headers.get("Content-Length"):
                    metadata["is_live"] = False
        candidates = ["httpstream://" + url]
    last_error: Exception | None = None
    for candidate in candidates:
        try:
            if metadata is not None and hasattr(session, "resolve_url"):
                plugin_name, plugin_class, resolved = session.resolve_url(candidate)
                plugin = plugin_class(session, resolved)
                if plugin_name in {"twitch", "kick", "tiktok"} and any(
                    matcher.name in {"vod", "clip", "video"} and match
                    for matcher, match in zip(plugin.matchers, plugin.matches)
                ):
                    raise RoomUnavailable("这是点播作品或直播回放，请到「解析工作台」进行作品解析。", "vod")
                streams = plugin.streams()
                if streams:
                    metadata.update(plugin.get_metadata())
            else:
                streams = session.streams(candidate)
            if streams:
                return streams
        except RoomUnavailable:
            raise
        except Exception as error:
            last_error = error
    if last_error is not None:
        raise last_error
    return {}


def _proxied_media_url(
    target: str,
    base_url: str,
    headers: dict[str, str],
    *,
    manifest: bool = False,
) -> str:
    resolved = urllib.parse.urljoin(base_url, target.strip())
    if not resolved.startswith(("http://", "https://")):
        return target
    params = {"url": resolved}
    if headers.get("Referer"):
        params["referer"] = headers["Referer"]
    if headers.get("User-Agent"):
        params["user_agent"] = headers["User-Agent"]
    if headers.get("Origin"):
        params["origin"] = headers["Origin"]
    path = (
        "/api/live/manifest"
        if manifest or urllib.parse.urlparse(resolved).path.lower().endswith(".m3u8")
        else "/api/live/media"
    )
    return path + "?" + urllib.parse.urlencode(params)


def _rewrite_manifest(text: str, manifest_url: str, headers: dict[str, str]) -> str:
    rewritten = []
    next_line_is_manifest = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            rewritten.append(line)
            continue
        if stripped.startswith("#"):
            tag = stripped.split(":", 1)[0].upper()
            uri_is_manifest = tag in {
                "#EXT-X-I-FRAME-STREAM-INF",
                "#EXT-X-MEDIA",
                "#EXT-X-RENDITION-REPORT",
            }
            line = re.sub(
                r'URI=(\"|\')([^\"\']+)(\"|\')',
                lambda match: "URI=" + match.group(1) + _proxied_media_url(
                    match.group(2), manifest_url, headers, manifest=uri_is_manifest
                ) + match.group(3),
                line,
            )
            rewritten.append(line)
            if tag == "#EXT-X-STREAM-INF":
                next_line_is_manifest = True
            continue
        rewritten.append(
            _proxied_media_url(stripped, manifest_url, headers, manifest=next_line_is_manifest)
        )
        next_line_is_manifest = False
    return "\n".join(rewritten) + "\n"


class _ValidatedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, site=None):
        super().__init__()
        self.site = site

    def redirect_request(self, request, response, code, message, headers, new_url):
        if self.site:
            from backend.materials.catalog import permitted
            if not permitted(new_url, self.site):
                raise ValueError('媒体跳转超出来源平台范围。')
        _validate_remote_url(new_url)
        return super().redirect_request(request, response, code, message, headers, new_url)


def _safe_urlopen(request: urllib.request.Request, timeout: float, *, site=None):
    if shared():
        _validate_remote_url(request.full_url)
    if site:
        from backend.materials.catalog import permitted
        if not permitted(request.full_url, site):
            raise ValueError('不属于当前来源平台的媒体地址。')
    handler = _ValidatedRedirectHandler(site)
    opener = (urllib.request.build_opener(urllib.request.ProxyHandler({}), handler) if site else
              urllib.request.build_opener(handler))
    return opener.open(request, timeout=timeout)


def _read_manifest(url: str, headers: dict[str, str], *, timeout: float = 20) -> tuple[str, str]:
    _validate_remote_url(url)
    request_headers = {"User-Agent": headers.get("User-Agent") or "Mozilla/5.0", "Accept-Encoding": "identity"}
    for name in ("Referer", "Origin"):
        if headers.get(name):
            request_headers[name] = headers[name]
    request = urllib.request.Request(url, headers=request_headers)
    with _safe_urlopen(request, timeout=timeout) as response:
        payload = response.read(4 * 1024 * 1024 + 1)
        if len(payload) > 4 * 1024 * 1024:
            raise RuntimeError("直播清单超过允许大小")
        text = payload.decode(response.headers.get_content_charset() or "utf-8", "replace")
        final_url = response.geturl()
    if not text.lstrip("\ufeff \t\r\n").startswith("#EXTM3U"):
        raise RuntimeError("目标地址没有返回 HLS 直播清单")
    return text, final_url


def _fetch_manifest(url: str, headers: dict[str, str]) -> str:
    text, final_url = _read_manifest(url, headers)
    return _rewrite_manifest(text, final_url, headers)


def _hls_live_status(item: dict[str, Any], *, depth: int = 0) -> bool | None:
    """Only media playlists can distinguish a live stream from a completed video."""
    if not item.get("url"):
        return None
    try:
        text, base = _read_manifest(item["url"], item["http_headers"], timeout=5)
    except (OSError, ValueError, RuntimeError, LookupError, HTTPException):
        return None
    tags = {line.strip().upper() for line in text.splitlines() if line.startswith("#EXT")}
    if "#EXT-X-ENDLIST" in tags or "#EXT-X-PLAYLIST-TYPE:VOD" in tags:
        return False
    if any(tag.startswith(("#EXTINF:", "#EXT-X-PART:")) for tag in tags):
        return True
    if depth < 2 and any(tag.startswith("#EXT-X-STREAM-INF:") for tag in tags):
        nested = next((s.strip() for s in text.splitlines() if s.strip() and not s.lstrip().startswith("#")), "")
        if nested:
            return _hls_live_status({**item, "url": urllib.parse.urljoin(base, nested)}, depth=depth + 1)
    return None


class DouyuLines:
    """Select one alternate line advertised by Douyu, using a separate plugin session."""

    def __init__(self, requested: str = ""):
        self.requested = requested
        self.current = ""
        self.labels: dict[str, str] = {}

    def bind(self, http) -> None:
        http.hooks["response"].append(self._read_options)
        if not self.requested:
            return
        # The plugin doesn't expose a CDN option. Only fill its empty line selector;
        # all other requests and settings stay with this one session's plugin.
        post = http.post

        def choose_line(url, *args, **kwargs):
            form = kwargs.get("data")
            if (isinstance(form, dict) and form.get("cdn") == ""
                    and urllib.parse.urlsplit(url).hostname == "www.douyu.com"):
                kwargs["data"] = {**form, "cdn": self.requested}
            return post(url, *args, **kwargs)

        http.post = choose_line

    def _read_options(self, response, *args, **kwargs):
        if (self.current or urllib.parse.urlsplit(response.url).hostname != "www.douyu.com"
                or "json" not in response.headers.get("Content-Type", "").lower()):
            return
        try:
            data = response.json().get("data")
        except (AttributeError, ValueError):
            return
        if not isinstance(data, dict) or not data.get("rtmp_url"):
            return
        self.current = str(data.get("rtmp_cdn") or "")
        for entry in data.get("cdnsWithName") or []:
            if isinstance(entry, dict) and re.fullmatch(r"[\w-]{1,64}", str(entry.get("cdn") or "")):
                self.labels[entry["cdn"]] = str(entry.get("name") or entry["cdn"])[:32]


def _flv_available(detail: dict) -> bool:
    item = next((f for f in detail["formats"] if f["stream_name"] == "worst"), detail["formats"][0])
    try:
        _validate_remote_url(item["url"])
        request = urllib.request.Request(item["url"], headers=item["http_headers"])
        with _safe_urlopen(request, timeout=3) as response:
            return response.read(3) == b"FLV"
    except (OSError, HTTPException, ValueError):
        return False


def _douyu_extract(url: str) -> dict:
    first = DouyuLines()
    detail = _streamlink_extract(url, douyu=first)
    alternate = next((key for key in first.labels if key != first.current), None)
    if not first.current or not alternate:
        return detail
    second = DouyuLines(alternate)
    try:
        other = _streamlink_extract(url, douyu=second)
    except Exception:
        return detail
    if second.current != alternate:
        return detail
    first_ok = _flv_available(detail)
    if not first_ok and _flv_available(other):
        detail, other = other, detail
        first, second = second, first
    for item in detail["formats"]:
        item["line"] = first.labels.get(first.current, "默认线路")
    for item in other["formats"]:
        if item["stream_name"] in {"best", "worst"} or item.get("use_plugin") or item["protocol"] != "flv":
            continue
        item["line"] = second.labels.get(second.current, "备用线路")
        item["stream_name"] = "alt-" + item["stream_name"]
        item["format_id"] = "alt-" + item["format_id"]
        detail["formats"].append(item)
    return detail


def _streamlink_extract(url: str, *, douyu: DouyuLines | None = None) -> dict[str, Any]:
    session = _new_streamlink_session()
    try:
        from streamlink.stream.hls import HLSStream
        from streamlink.stream.http import HTTPStream

        if douyu:
            douyu.bind(session.http)
        metadata = {}
        streams = _get_streams(session, url, metadata)
        formats = []
        for index, (name, stream) in enumerate(streams.items()):
            protocol = getattr(stream, "__shortname__", None) or re.sub(r"Stream$", "", type(stream).__name__).lower()
            stream_url = _stream_url(stream)
            if urllib.parse.urlparse(stream_url).path.lower().endswith(".flv"):
                protocol = "flv"
            stream_args = getattr(stream, "args", {})
            headers = _safe_media_headers(dict(getattr(getattr(session, "http", None), "headers", {})))
            if isinstance(stream_args, dict):
                headers.update(_safe_media_headers(stream_args.get("headers")))
            formats.append(
                {
                    "format_id": f"streamlink-{index}",
                    "stream_name": str(name),
                    "quality": str(name),
                    "protocol": protocol,
                    "url": stream_url,
                    "http_headers": headers,
                    "engine": "streamlink",
                    "use_plugin": type(stream) not in (HLSStream, HTTPStream),
                }
            )
        if formats:
            formats.sort(key=lambda item: (item["stream_name"] not in {"best", "source"}, item["stream_name"]))
            is_live = True
            path = urllib.parse.urlparse(url).path.lower()
            if _platform_name(url) == "YouTube":
                hls = next((f for f in formats if f["protocol"] == "hls"), None)
                if not hls:
                    raise RuntimeError("无法确认 YouTube 直播状态")
                is_live = _hls_live_status(hls)
            elif path.endswith(".m3u8"):
                is_live = _hls_live_status(formats[0])
            elif path.endswith(".flv"):
                is_live = metadata.get("is_live")
            label = "直播" if is_live else ("点播" if is_live is False else formats[0]["protocol"].upper())
            return {
                "title": metadata.get("title") or f"{_platform_name(url)} {label}",
                "uploader": metadata.get("author") or "",
                "platform": _platform_name(url),
                "is_live": is_live,
                "source": url,
                "engine": "Streamlink",
                "formats": formats,
            }
        raise RuntimeError("Streamlink 没有找到可用直播流")
    finally:
        _close_streamlink_session(session)


def _ytdlp_extract(url: str) -> dict[str, Any]:
    yt_dlp = engines.yt_dlp.load()
    options: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "nocolor": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 10,
        "retries": 1,
        "extractor_retries": 1,
    }
    if cookiefile := ytdlp_cookiefile():
        options["cookiefile"] = cookiefile
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=False)
    if not isinstance(info, dict):
        raise RuntimeError("yt-dlp 没有返回直播信息")
    if info.get("is_live") is not True and info.get("live_status") != "is_live":
        raise RuntimeError("该链接当前没有识别为直播，可能尚未开播或已结束")
    formats = []
    for index, item in enumerate(info.get("formats") or [info]):
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("url"), str)
            or not item["url"].startswith(("http://", "https://"))
        ):
            continue
        formats.append(
            {
                "format_id": str(item.get("format_id") or f"live-{index}"),
                "quality": item.get("format_note") or item.get("resolution") or item.get("format_id") or "直播流",
                "protocol": item.get("protocol") or "unknown",
                "ext": item.get("ext"),
                "vcodec": item.get("vcodec"),
                "acodec": item.get("acodec"),
                "url": item["url"],
                "width": item.get("width"),
                "height": item.get("height"),
                "fps": item.get("fps"),
                "tbr": item.get("tbr"),
                "http_headers": {**_safe_media_headers(info.get("http_headers")),
                                 **_safe_media_headers(item.get("http_headers"))},
                "engine": "yt-dlp",
            }
        )
    if (
        not formats
        and isinstance(info.get("url"), str)
        and info["url"].startswith(("http://", "https://"))
    ):
        formats.append(
            {
                "format_id": str(info.get("format_id") or "live"),
                "quality": info.get("format_note") or info.get("resolution") or "直播流",
                "protocol": info.get("protocol") or "unknown",
                "url": info["url"],
                "http_headers": _safe_media_headers(info.get("http_headers")),
                "engine": "yt-dlp",
            }
        )
    if not formats:
        raise RuntimeError("yt-dlp 找到直播间，但没有可用播放流")
    return {
        "title": info.get("title") or info.get("description") or "直播",
        "platform": _platform_name(url),
        "uploader": info.get("uploader") or info.get("channel") or "",
        "thumbnail": info.get("thumbnail") or "",
        "is_live": True,
        "source": url,
        "engine": "yt-dlp",
        "formats": formats,
    }


_MOBILE_SHARES = {"b23.tv", "www.b23.tv", "v.douyin.com", "v.kuaishou.com", "v.kuaishou.cn",
                  "v.huya.com", "vm.tiktok.com", "vt.tiktok.com"}
_BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36")


def _douyin_room_info(url: str, ref: tuple[str, str]) -> dict:
    """One anonymous visit. Only contact the platform; do not persist shared cookies."""
    kind, identifier = ref
    headers = {"User-Agent": _BROWSER_UA, "Accept-Encoding": "identity"}
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar), _DouyinRedirect())

    def read(target, *, referer=None):
        if shared():
            _validate_remote_url(target)
        request = urllib.request.Request(target, headers={**headers, **({'Referer': referer} if referer else {})})
        with opener.open(request, timeout=6) as response:
            return response.read(4 * 1024 * 1024).decode('utf-8', 'replace')

    try:
        if kind == 'web_rid':
            page = read(url)
            detail = page_parser(url)(page)
            if detail.get('variants'):
                return detail
            if any(mark in page for mark in ('安全验证', '请完成验证', '请登录后观看')):
                raise RoomUnavailable('抖音要求验证或登录，未返回公开直播流。', 'restricted')
            endpoint = 'https://live.douyin.com/webcast/room/web/enter/'
            params = dict(aid='6383', app_name='douyin_web', live_id='1', device_platform='web',
                          language='zh-CN', browser_language='zh-CN', browser_name='Chrome',
                          browser_platform='MacIntel', browser_version='135.0.0.0', web_rid=identifier)
        else:
            endpoint = 'https://webcast.amemv.com/webcast/room/reflow/info/'
            params = dict(type_id='0', live_id='1', room_id=identifier, app_id='1128')
        response = json.loads(read(endpoint + '?' + urllib.parse.urlencode(params), referer=url))
        data = response.get('data') or {}
        rooms = data.get('data') if kind == 'web_rid' else [data.get('room')]
        if response.get('status_code') or not rooms or not isinstance(rooms[0], dict):
            raise RoomUnavailable('抖音没有返回这个房间的信息，请确认房间地址和开播状态。', 'unavailable')
        detail = douyin_streams(rooms[0], data.get('user') or {})
        if not detail['variants']:
            raise RoomUnavailable('抖音没有向访客提供可用的直播流。', 'restricted')
        return detail
    except urllib.error.HTTPError as error:
        error.close()
        if error.code in (401, 403, 429):
            raise RoomUnavailable('抖音限制了本次访问，请稍后在原平台确认。', 'restricted') from None
        raise RoomUnavailable('抖音直播间暂时不可用，请检查链接。', 'unavailable') from None
    except (ValueError, RecursionError, TypeError, AttributeError, KeyError):
        raise RoomUnavailable('抖音未返回可用的公开直播信息，请确认房间正在直播。', 'unavailable') from None


class _DouyinRedirect(_ValidatedRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        if urllib.parse.urlsplit(new_url).hostname not in {
                'v.douyin.com', 'www.douyin.com', 'douyin.com', 'live.douyin.com', 'www.iesdouyin.com',
                'webcast.amemv.com', 'iesdouyin.com'}:
            raise RoomUnavailable('分享链接没有指向抖音直播间。', 'unsupported')
        return super().redirect_request(request, response, code, message, headers, new_url)


def _room_url(value: Any) -> str:
    url = share_url(value)
    if shared() and not valid_live_source(url):
        raise ValueError("站点仅支持已开放平台的直播间，请粘贴直播间页面链接。")
    _validate_remote_url(url)
    if urllib.parse.urlsplit(url).hostname in _MOBILE_SHARES:
        request = urllib.request.Request(url, headers={"User-Agent": _BROWSER_UA})
        open_url = (urllib.request.build_opener(urllib.request.ProxyHandler({}), _DouyinRedirect()).open
                    if urllib.parse.urlsplit(url).hostname == 'v.douyin.com' else _safe_urlopen)
        with open_url(request, timeout=8) as response:
            url = share_url(response.geturl())
        if shared() and not valid_live_source(url):
            raise ValueError("分享链接未指向已开放的直播平台。")
        _validate_remote_url(url)
    if _platform_name(url) == '抖音' and not douyin_ref(url) and not urllib.parse.urlsplit(url).path.lower().endswith(('.m3u8', '.flv')):
        raise RoomUnavailable('请打开抖音直播间再复制地址。只含搜索词或短视频的页面没有直播流。', 'unsupported')
    return url


def _room_details(url: str) -> dict:
    if ref := douyin_ref(url):
        return _douyin_room_info(url, ref)
    parser = page_parser(url)
    if not parser:
        return {}
    try:
        request = urllib.request.Request(url, headers={"User-Agent": _BROWSER_UA, "Accept-Encoding": "identity"})
        with _safe_urlopen(request, timeout=6) as response:
            if page_parser(response.geturl()) is not parser:
                return {}
            page = response.read(3 * 1024 * 1024).decode("utf-8", "replace")
        return parser(page)
    except (OSError, HTTPException, ValueError, TypeError):
        return {}


def _page_result(url: str, meta: dict) -> dict | None:
    formats = []
    seen = set()
    for variant in meta.get("variants", [])[:60]:
        target = variant.url
        if not isinstance(target, str) or not target.startswith(("https://", "http://")) or target in seen:
            continue
        seen.add(target)
        formats.append({
            "format_id": f"web-{len(formats)}", "quality": str(variant.quality), "protocol": variant.protocol,
            "line": variant.line, "rank": variant.rank,
            "width": variant.width, "height": variant.height, "fps": variant.fps, "bitrate": variant.bitrate,
            "url": target, "http_headers": {"Referer": url, "User-Agent": _BROWSER_UA}, "engine": "web",
        })
    if not formats:
        return None
    return {
        "title": meta.get("title") or f"{_platform_name(url)}直播", "uploader": meta.get("uploader") or "",
        "thumbnail": meta.get("thumbnail") or "", "platform": _platform_name(url), "is_live": True,
        "engine": "直播间公开页面", "source": url, "formats": formats,
    }


def _public_player(url: str) -> dict | None:
    """Last resort for public HTML5 players with no dedicated extractor."""
    if page_parser(url) or urllib.parse.urlsplit(url).path.lower().endswith((".m3u8", ".flv", ".mp4")):
        return None
    try:
        request = urllib.request.Request(url, headers={"User-Agent": _BROWSER_UA, "Accept-Encoding": "identity"})
        with _safe_urlopen(request, timeout=5) as response:
            mime = response.headers.get_content_type().lower()
            base = response.geturl()
            if mime in {"application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl"}:
                meta = {"variants": [Variant("默认画质", "hls", base)]}
            elif mime in {"text/html", "application/xhtml+xml"}:
                page = PublicMediaPage(base)
                page.feed(response.read(1024 * 1024).decode(response.headers.get_content_charset() or "utf-8", "replace"))
                meta = {"title": page.title, "variants": page.variants}
            else:
                return None
        detail = _page_result(url, meta)
    except (OSError, HTTPException, ValueError, LookupError):
        return None
    if not detail:
        return None
    verified = []
    for item in detail["formats"][:3]:
        try:
            if item["protocol"] == "hls":
                if _hls_live_status(item) is True:
                    verified.append(item)
            else:
                _validate_remote_url(item["url"])
                request = urllib.request.Request(item["url"], headers=item["http_headers"])
                with _safe_urlopen(request, timeout=4) as response:
                    if not response.headers.get("Content-Length") and response.read(3) == b"FLV":
                        verified.append(item)
        except (OSError, HTTPException, ValueError):
            continue
    detail["formats"] = verified
    return detail if verified else None


def _live_problem(errors: list[str]) -> RoomUnavailable:
    message = " ".join(errors).lower()
    if any(key in message for key in ("not live", "not currently live", "is offline", "currently offline", "未开播", "已结束")):
        return RoomUnavailable("这个直播间目前未开播或已结束，请开播后重试。")
    if any(key in message for key in ("timeout", "timed out", "connection", "ssl", "proxy", "network")):
        return RoomUnavailable("连接直播平台失败，请检查网络或稍后重试。", "network")
    if any(key in message for key in ("forbidden", "403", "429", "sign in", "login", "private", "geo restricted")):
        return RoomUnavailable("平台暂未开放这场直播的公开访问，请在原页面确认观看条件。", "restricted")
    if "unsupported url" in message or "no plugin" in message:
        return RoomUnavailable("暂未识别这个直播间。请粘贴正在开播的房间链接，或公开的 M3U8、FLV 地址。", "unsupported")
    return RoomUnavailable("没有取得可用直播流。请确认主播正在开播，并重新复制直播间链接。", "unavailable")


def resolve_live(url: str) -> dict[str, Any]:
    meta = _room_details(url)
    if result := _page_result(url, meta):
        return result
    errors = []
    use_douyu = _platform_name(url) == "斗鱼" and not urllib.parse.urlsplit(url).path.endswith((".flv", ".m3u8"))
    for extractor in (_douyu_extract if use_douyu else _streamlink_extract, _ytdlp_extract):
        try:
            result = extractor(url)
            for key in ("title", "uploader", "thumbnail"):
                if meta.get(key):
                    result[key] = meta[key]
            return result
        except RoomUnavailable:
            raise
        except Exception as error:
            errors.append(str(error))
    problem = _live_problem(errors)
    if problem.code in {"unsupported", "unavailable", "offline"} and _platform_name(url) == (
        urllib.parse.urlsplit(url).hostname or ""
    ).removeprefix("www."):
        if player := _public_player(url):
            return player
    raise problem


@router.post("/api/live/parse", openapi_extra=URL_BODY)
async def parse_live(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"success": False, "error": "Invalid JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"success": False, "error": "请求内容必须是 JSON 对象"}, status_code=400)
    url = ""
    try:
        loop = asyncio.get_running_loop()
        async with asyncio.timeout(35):
            url = await loop.run_in_executor(_parse_executor, _room_url, body.get("url"))
            if preview := channels_preview_response(url, live=True):
                return preview
            data = await loop.run_in_executor(_parse_executor, resolve_live, url)
    except RoomUnavailable as error:
        return JSONResponse({"success": False, "code": error.code, "error": str(error)}, status_code=422)
    except ValueError as error:
        return JSONResponse({"success": False, "error": str(error)}, status_code=400)
    except (OSError, HTTPException):
        return JSONResponse({"success": False, "code": "network", "error": "无法连接直播间，请稍后再试。"}, status_code=504)
    prepare_formats(data, engines.streamlink.available)
    if any(item.get("recordable") for item in data.get("formats", [])):
        _remember_result(data, member(request))
    remember_media(request, data, live=True)
    return JSONResponse({"success": True, "data": data})


@router.get("/api/live/manifest")
async def proxy_live_manifest(
    request: Request,
    url: str,
    referer: str = "",
    user_agent: str = "",
    origin: str = "",
):
    if denied := require_grant(request, 'live', url):
        return denied
    headers = _safe_media_headers({"Referer": referer, "User-Agent": user_agent, "Origin": origin})
    try:
        loop = asyncio.get_running_loop()
        manifest = await loop.run_in_executor(_executor, _fetch_manifest, url, headers)
    except ValueError as error:
        return Response(str(error), status_code=502, media_type="text/plain")
    except Exception:
        return Response("无法读取直播清单，请切换线路或重新解析。", status_code=502, media_type="text/plain")
    if member(request):
        request.app.state.grants.playlist(member(request), manifest)
    return Response(
        manifest,
        media_type="application/vnd.apple.mpegurl",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/live/media")
@router.head("/api/live/media")
async def proxy_live_media(
    request: Request,
    url: str,
    referer: str = "",
    user_agent: str = "",
    origin: str = "",
):
    if denied := require_grant(request, 'live', url):
        return denied
    try:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(_executor, _validate_remote_url, url)
    except Exception as error:
        return Response(str(error), status_code=400, media_type="text/plain")
    from backend.media_api import _proxy_stream

    return await _proxy_stream(
        url,
        method=request.method,
        referer=referer,
        user_agent=user_agent,
        origin=origin,
        byte_range=request.headers.get("range"),
        opener=urllib.request.build_opener(_ValidatedRedirectHandler()),
    )


def _prune_results() -> None:
    now = time.monotonic()
    for key, (deadline, _) in list(_recent_results.items()):
        if deadline <= now:
            _recent_results.pop(key, None)


def _remember_result(detail: dict, owner: int = 0) -> None:
    # Browsers send a reference to the chosen result, never an arbitrary recording URL.
    _prune_results()
    if len(_recent_results) >= (16 if owner else 64):
        _recent_results.pop(next(iter(_recent_results)))
    key = uuid.uuid4().hex
    detail["result_id"] = key
    _recent_results[(owner, key)] = (time.monotonic() + 180, detail)


def _quality_number(name: str) -> int:
    match = re.match(r"[0-9]+", name)
    return int(match[0]) if match else 0


def _record_stream(session, job: dict):
    selected = job.get("selected") or {}
    target = selected.get("url")
    protocol = selected.get("protocol")
    if target and protocol in {"flv", "hls"} and not selected.get("use_plugin"):
        from streamlink.stream.hls import HLSStream
        from streamlink.stream.http import HTTPStream

        _validate_remote_url(target)
        headers = _safe_media_headers(selected.get("http_headers"))
        if protocol == "flv":
            return HTTPStream(session, target, headers=headers)
        # Some platforms wrap even a single selected quality in a master playlist.
        if selected.get("engine") != "streamlink":
            variants = HLSStream.parse_variant_playlist(session, target, name_key="pixels", headers=headers)
            if variants:
                return max(variants.items(), key=lambda pair: _quality_number(pair[0]))[1]
        return HLSStream(session, target, headers=headers)
    stream = _get_streams(session, job["source"]).get(job["stream_name"])
    if stream is None:
        raise RuntimeError("直播档位已失效，请重新解析直播间后再录制")
    return stream


def _release_reader(job: dict) -> None:
    # A simultaneous stop and end-of-stream must close the same reader only once.
    with _recordings_lock:
        reader, job["reader"] = job.get("reader"), None
    if reader is not None:
        with contextlib.suppress(Exception):
            reader.close()


def _record_worker(job_id: str) -> None:
    with _recordings_lock:
        job = _recordings.get(job_id)
        if not job:
            return
        target = Path(job["path"])
        stop_event = job["stop_event"]
        job.update(status="connecting", updated_at=time.time())
    session = None
    created = False
    failure = ""
    try:
        if stop_event.is_set():
            return
        session = _new_streamlink_session()
        from streamlink import StreamError

        for attempt in range(2):
            try:
                stream = _record_stream(session, job)
                if stop_event.is_set():
                    return
                reader = stream.open()
                with _recordings_lock:
                    job["reader"] = reader
                if stop_event.is_set():
                    return
                first = reader.read(64 * 1024)
                break
            except (OSError, StreamError):
                _release_reader(job)
                if attempt or stop_event.wait(0.75):
                    raise
        if not first:
            failure = "未收到直播数据，请尝试其他线路。"
            return
        if target.suffix == ".flv" and not first.startswith(b"FLV"):
            failure = "该线路未返回 FLV 视频，请尝试其他线路。"
            return
        if first.lstrip().startswith((b"<", b"{", b"#EXTM3U")):
            failure = "直播地址已失效，请重新解析。"
            return
        if target.suffix == ".ts" and first[4:8] in {b"ftyp", b"styp", b"moof"}:
            target = target.with_suffix(".mp4")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as output:
            created = True
            chunk = first
            deadline = time.monotonic() + MAX_RECORD_SECONDS
            while chunk:
                if job.get("owner") and (job["bytes_written"] + len(chunk) > MAX_FILE_BYTES or time.monotonic() >= deadline):
                    failure = "已达到单次录制上限，可下载已录制的部分。"
                    break
                output.write(chunk)
                now = time.time()
                with _recordings_lock:
                    if not job["bytes_written"]:
                        job.update(status="recording", started_at=now, path=str(target))
                    job["bytes_written"] += len(chunk)
                    job["updated_at"] = now
                if stop_event.is_set():
                    break
                chunk = reader.read(64 * 1024)
    except Exception as error:
        failure = "直播流中断，可下载已录制的部分。" if job["bytes_written"] else "无法读取直播流，请更换线路或重新解析。"
        if isinstance(error, OSError) and error.errno == 28:
            failure = "磁盘空间不足，录制已停止。"
        elif isinstance(error, (FileExistsError, PermissionError, NotADirectoryError)):
            failure = "无法写入录制文件，请检查下载目录。"
    finally:
        finished_at = time.time()
        _release_reader(job)
        if session is not None:
            with contextlib.suppress(Exception):
                _close_streamlink_session(session)
        if created and not job["bytes_written"]:
            with contextlib.suppress(OSError):
                target.unlink(missing_ok=True)
        with _recordings_lock:
            stopped = stop_event.is_set()
            state = "stopped" if stopped else ("error" if failure else "finished")
            job.update(status=state, error="" if stopped else failure, updated_at=finished_at)
            job.pop("selected", None)
        if charge := job.get("charge"):
            charge.finish('ready' if job["bytes_written"] else 'failed')


def _recording_public(job_id: str, owner: int = 0) -> dict[str, Any] | None:
    with _recordings_lock:
        job = _recordings.get(job_id)
        if not job or job.get("owner", 0) != owner:
            return None
        return {
            "job_id": job_id,
            "quality": job.get("quality", job["stream_name"]),
            "elapsed": max(0, int((time.time() if job["status"] == "recording" else job["updated_at"])
                                  - job["started_at"])) if job.get("started_at") else 0,
            "title": job.get("title", "直播"),
            "status": job["status"],
            "stream_name": job["stream_name"],
            "bytes_written": job["bytes_written"],
            "filename": Path(job["path"]).name,
            "error": job.get("error", ""),
            "download_url": f"/api/live/recordings/{job_id}/file"
            if job["status"] in {"stopped", "finished", "error"} and job["bytes_written"] > 0
            else "",
        }


def _cleanup_recordings() -> None:
    now = time.time()
    cutoff = now - 12 * 60 * 60
    empty_cutoff = now - 5 * 60
    with _recordings_lock:
        expired = [
            (job_id, Path(job["path"]))
            for job_id, job in _recordings.items()
            if job["status"] in {"stopped", "finished", "error"}
            and job.get("updated_at", 0) < (empty_cutoff if job.get("owner") and not job["bytes_written"] else cutoff)
        ]
        paths = [path for job_id, path in expired if _recordings[job_id]["bytes_written"]]
        for job_id, _path in expired:
            _recordings.pop(job_id, None)
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _remove_recording(job_id: str) -> None:
    with _recordings_lock:
        job = _recordings.pop(job_id, None)
    if job:
        try:
            Path(job["path"]).unlink(missing_ok=True)
        except OSError:
            pass


@router.post("/api/live/recordings", openapi_extra=RECORDING_BODY, status_code=202)
async def start_live_recording(request: Request):
    _cleanup_recordings()
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"success": False, "error": "Invalid JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"success": False, "error": "请求内容必须是 JSON 对象"}, status_code=400)
    source = str(body.get("url") or "").strip()
    stream_name = str(body.get("stream_name") or "").strip()
    if not stream_name:
        return JSONResponse({"success": False, "error": "直播链接或清晰度无效"}, status_code=400)
    if not engines.streamlink.available:
        return JSONResponse({"success": False, "error": "Streamlink 未安装"}, status_code=503)
    result_id = body.get("result_id")
    if member(request) and not result_id:
        return JSONResponse({"success": False, "error": "请先解析直播间后再录制。"}, status_code=409)
    if result_id:
        expires, detail = _recent_results.get((member(request), str(result_id)), (0, {}))
        if expires <= time.monotonic() or source != detail.get("source"):
            return JSONResponse({"success": False, "error": "直播地址已过期，请重新解析再录制。"}, status_code=409)
    else:
        # Support existing API clients that only pass a room and stream name.
        loop = asyncio.get_running_loop()
        try:
            async with asyncio.timeout(35):
                source = await loop.run_in_executor(_parse_executor, _room_url, source)
                detail = await loop.run_in_executor(_parse_executor, resolve_live, source)
                prepare_formats(detail, True)
        except ValueError as error:
            return JSONResponse({"success": False, "error": str(error)}, status_code=400)
        except RoomUnavailable as error:
            return JSONResponse({"success": False, "error": str(error)}, status_code=422)
        except (OSError, HTTPException):
            return JSONResponse({"success": False, "error": "暂时无法连接直播间，请稍后重试。"}, status_code=504)
    if detail.get("is_live") is False:
        return JSONResponse({"success": False, "error": "该清单已结束或是点播视频，请到「解析工作台」进行作品解析"}, status_code=422)
    selected = next((f for f in detail.get("formats", []) if f.get("stream_name") == stream_name), None)
    if not selected or selected.get("recordable") is False:
        return JSONResponse({"success": False, "error": "该档位不可录制，请切换清晰度或重新解析。"}, status_code=409)
    job_id = uuid.uuid4().hex
    protocol = selected.get("protocol")
    extension = {"hls": "ts", "dash": "mp4", "flv": "flv"}.get(protocol, "stream")
    filename = f"live-{int(time.time())}-{job_id if member(request) else job_id[:8]}.{extension}"
    with _recordings_lock:
        active_count = sum(
            job["status"] in {"queued", "connecting", "recording"}
            for job in _recordings.values()
        )
        owner = member(request)
        limit = 1 if owner else 2
        if active_count >= limit:
            return JSONResponse({"success": False, "error": f"最多同时录制 {limit} 路直播，请稍后重试。"}, status_code=429)
        if owner and (sum(1 for j in _recordings.values() if j.get('owner') == owner and j['bytes_written']) >= 3
                      or sum(1 for j in _recordings.values() if j['bytes_written']) >= 12):
            return JSONResponse({'success':False,'error':'待取回的录制文件较多，请先下载已有文件或等待清理。'}, status_code=429)
        title = detail.get("title") or _platform_name(source)
        charge = charge_download(request, source, title, 'live')
        if isinstance(charge, JSONResponse):
            return charge
        _recordings[job_id] = {
            "owner": owner,
            "title": title,
            "charge": charge,
            "source": source,
            "stream_name": stream_name,
            "selected": selected,
            "quality": " · ".join(filter(None, [selected.get("display_label") or stream_name,
                                               selected.get("line"), (protocol or "").upper()])),
            "path": str((request.app.state.recording_dir / str(owner) if owner else _RECORDINGS_DIR) / filename),
            "status": "queued",
            "bytes_written": 0,
            "stop_event": threading.Event(),
            "reader": None,
            "updated_at": time.time(),
        }
    try:
        _record_executor.submit(_record_worker, job_id)
    except RuntimeError:
        charge.finish('refunded')
        with _recordings_lock:
            _recordings.pop(job_id, None)
        return JSONResponse({"success": False, "error": "录制服务暂时不可用，请稍后重试。"}, status_code=503)
    return JSONResponse({"success": True, "data": _recording_public(job_id, member(request))}, status_code=202)


@router.get("/api/live/recordings/{job_id}")
async def get_live_recording(job_id: str, request: Request):
    _cleanup_recordings()
    job = _recording_public(job_id, member(request))
    if not job:
        return JSONResponse({"success": False, "error": "录制任务不存在"}, status_code=404)
    return JSONResponse({"success": True, "data": job})


@router.post("/api/live/recordings/{job_id}/stop")
async def stop_live_recording(job_id: str, request: Request):
    with _recordings_lock:
        job = _recordings.get(job_id)
        if not job or job.get("owner", 0) != member(request):
            return JSONResponse({"success": False, "error": "录制任务不存在"}, status_code=404)
        if job["status"] in {"stopped", "finished", "error"}:
            return JSONResponse({"success": True, "data": _recording_public(job_id, member(request))})
        closing = job["stop_event"].is_set()
        job["stop_event"].set()
        close_now = not closing and job.get("reader") is not None
    if close_now:
        await asyncio.to_thread(_release_reader, job)
    return JSONResponse({"success": True, "data": _recording_public(job_id, member(request))})


@router.get("/api/live/recordings/{job_id}/file")
async def download_live_recording(job_id: str, request: Request):
    with _recordings_lock:
        job = _recordings.get(job_id)
        if not job or job.get("owner", 0) != member(request):
            return JSONResponse({"success": False, "error": "录制任务不存在"}, status_code=404)
        if (job["status"] not in {"stopped", "finished", "error"}
                or not job["bytes_written"] or not Path(job["path"]).is_file()):
            return JSONResponse({"success": False, "error": "请先停止录制，或等待直播结束"}, status_code=409)
        path = Path(job["path"])
    return FileResponse(
        path,
        filename=path.name,
        # Partial requests (for example a download manager's size probe) need the file again.
        background=None if "range" in request.headers else BackgroundTask(_remove_recording, job_id),
    )
