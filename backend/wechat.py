"""Resolve public WeChat Channels shares without forwarding account credentials."""
from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.responses import JSONResponse

from backend.sharing import MAX_METADATA_BYTES, shared

_ORIGIN = "https://channels.weixin.qq.com"
_PREVIEW = _ORIGIN + "/finder-preview/pages/sph?id="
_PUBLIC_API = "https://ynvan.com/api/parse"
_MEDIA_HEADERS = {"Referer": _ORIGIN + "/"}


def public_resolver_mode() -> str:
    """Keep the original on/off switch unambiguous, even after a server rollback."""
    value = os.getenv("XDOWNLOAD_WECHAT_PUBLIC", "0" if shared() else "1").strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return "auto"
    if shared() and value == "0" and os.getenv("XDOWNLOAD_WECHAT_ASK") == "1":
        return "ask"
    return "off"


def channels_share_id(url: str) -> str:
    if not isinstance(url, str) or any(c.isspace() or ord(c) < 32 for c in url):
        return ""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() != parsed.hostname:
        return ""
    path = parsed.path.rstrip("/")
    if parsed.hostname == "weixin.qq.com" and path.startswith("/sph/"):
        share_id = path.removeprefix("/sph/")
    elif parsed.hostname == "channels.weixin.qq.com" and path == "/finder-preview/pages/sph":
        ids = parse_qs(parsed.query, keep_blank_values=True).get("id", [])
        share_id = ids[0] if len(ids) == 1 else ""
    else:
        return ""
    return share_id if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", share_id) else ""


_FAILURES = {
    "live": "这是视频号作品分享链接，请切换到「解析工作台」进行作品解析。",
    "restricted": "微信提示此内容暂时无法播放，请在微信中确认分享是否有效、作品是否公开。",
    "limited": "微信限制了请求频率，请稍后再试。",
    "official_network": "未能连接微信官方预览服务，请检查网络后重试。",
    "official_reply": "微信官方预览服务未返回有效的作品信息。",
    "no_video": "微信官方预览没有提供可播放的视频地址。",
    "media": "视频地址未通过播放检查，可能已经过期或当前网络无法访问。",
    "provider_network": "未能连接备用解析服务，请稍后再试。",
    "provider_empty": "备用服务也没有返回可用视频，请在微信中确认该作品是否可以公开播放。",
    "provider_cover_only": "这条作品的公开预览只有封面和文字，暂时无法在网页播放或下载。可打开微信官方页面，扫码观看。",
    "mismatch": "备用服务返回的作品与分享链接不符，已停止解析。",
    "failed": "未能完成视频号解析，请重新复制公开分享链接。",
}


def channels_preview_response(url: str, *, live: bool = False, detail: dict | None = None) -> JSONResponse | None:
    share_id = channels_share_id(url)
    if not share_id:
        return None
    code = "live" if live else (detail or {}).get("wechat_error", "failed")
    reason = _FAILURES.get(code, _FAILURES["failed"])
    mode = public_resolver_mode()
    can_retry = (mode == "ask" and code in {"no_video", "media", "official_network"}
                 and not (detail or {}).get("public_attempted"))
    if code in {"no_video", "media"} and mode == "off" and shared():
        reason += "本站未开启备用解析。管理员可在服务器运行 x wechat ask 开启逐次确认。"
    if code in {"official_network", "provider_network", "media"} and shared():
        reason += "管理员可运行 x diagnose 检查网络。"
    return JSONResponse(
        {
            "success": False,
            "error": reason,
            "error_code": "wechat_" + code,
            "can_retry_public": can_retry,
            "preview_url": _PREVIEW + share_id,
            "data": detail,
        },
        status_code=422,
    )


def _cdn_url(value: Any, *, image: bool = False) -> str:
    if not isinstance(value, str) or any(c.isspace() for c in value):
        return ""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    host = parsed.hostname or ""
    valid = host == "finder.video.qq.com" or host.endswith(".finder.video.qq.com")
    if image:
        valid = valid or host.endswith((".qlogo.cn", ".qpic.cn"))
    if not valid or parsed.netloc.lower() != host or parsed.scheme not in {"https", "http"}:
        return ""
    return parsed._replace(scheme="https", fragment="").geturl()


async def _feed_json(client, method, url, **kwargs):
    async with client.stream(method, url, **kwargs) as response:
        response.raise_for_status()
        if not shared():
            await response.aread()
            return response.json()
        content = bytearray()
        async for chunk in response.aiter_bytes(64 * 1024):
            if len(content) + len(chunk) > MAX_METADATA_BYTES:
                raise ValueError("作品信息过大，请尝试其他链接。")
            content.extend(chunk)
        return json.loads(content)


async def _official_feed(share_id: str) -> dict:
    preview = _PREVIEW + share_id
    async with httpx.AsyncClient(timeout=6) as client:
        # Only cookies and response status are needed from the preview page.
        async with client.stream("GET", preview) as page:
            page.raise_for_status()
        payload = await _feed_json(
            client, "POST", _ORIGIN + "/finder-preview/api/feed/get_feed_info",
            json={"baseReq": {"generalToken": ""}, "shortUri": share_id},
            headers={"Origin": _ORIGIN, "Referer": preview},
        )
        result = _obj(payload)
        if result.get("errCode") not in (None, 0, "0"):
            raise ValueError("微信预览请求失败")
        return _obj(result.get("data"))


async def _public_feed(short_url: str) -> dict:
    # Only send the canonical public share URL. No tracking parameters, cookies or auth headers.
    async with httpx.AsyncClient(timeout=20) as client:
        result = await _feed_json(client, "GET", _PUBLIC_API, params={"url": short_url})
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, dict) or data.get("source") != "wechat-channels":
            return {}
        return data


def _movie_duration(prefix: bytes | bytearray) -> float | None:
    """Read moov/mvhd in the existing probe. A large moov can extend past the prefix."""
    def boxes(start: int, limit: int):
        while start + 8 <= limit:
            size = int.from_bytes(prefix[start:start + 4], "big")
            header = 8
            if size == 1:
                if start + 16 > limit:
                    return
                size = int.from_bytes(prefix[start + 8:start + 16], "big")
                header = 16
            if size < header:
                return
            yield prefix[start + 4:start + 8], start + header, start + size
            start += size

    for kind, begin, end in boxes(0, len(prefix)):
        if kind != b"moov":
            continue
        limit = min(end, len(prefix))
        for name, pos, stop in boxes(begin, limit):
            if name != b"mvhd" or stop > limit or pos >= stop:
                continue
            # version + flags, creation and modification timestamps, timescale, duration
            width = {0: 4, 1: 8}.get(prefix[pos])
            if not width or pos + 8 + 3 * width > stop:
                continue
            scale_pos = pos + 4 + 2 * width
            scale = int.from_bytes(prefix[scale_pos:scale_pos + 4], "big")
            ticks = int.from_bytes(prefix[scale_pos + 4:scale_pos + 4 + width], "big")
            if scale and 0 < ticks < (1 << (8 * width)) - 1:
                return ticks / scale
    return None


def _track_size(prefix: bytes | bytearray) -> dict[str, int]:
    """Read the fixed-point display size from a complete MP4 track header, if present."""
    # The resolver often supplies zero dimensions. Never guess from a codec or cover.
    for entry in re.finditer(b"tkhd", prefix):
        pos = entry.start()
        if pos < 4 or pos + 4 >= len(prefix):
            continue
        size = {0: 92, 1: 104}.get(prefix[pos + 4])
        if not size or int.from_bytes(prefix[pos - 4:pos], "big") != size:
            continue
        end = pos - 4 + size
        if end > len(prefix):
            continue
        width = int.from_bytes(prefix[end - 8:end - 4], "big") >> 16
        height = int.from_bytes(prefix[end - 4:end], "big") >> 16
        if 0 < width <= 16384 and 0 < height <= 16384:
            return {"width": width, "height": height}
    return {}


async def _probe_format(client: httpx.AsyncClient, url: str, label: str) -> dict | None:
    """Check a bounded prefix; reject expired CDN pages and distinguish AVC from HEVC."""
    try:
        async with client.stream("GET", url, headers={**_MEDIA_HEADERS, "Range": "bytes=0-32767"}) as response:
            if response.status_code not in (200, 206):
                return None
            prefix = bytearray()
            async for chunk in response.aiter_bytes(8192):
                prefix.extend(chunk)
                if len(prefix) >= 32768:
                    break
            if prefix[4:8] != b"ftyp":
                return None
            size = (response.headers.get("content-range", "").split("/")[-1]
                    if response.status_code == 206 else response.headers.get("content-length", ""))
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError):
        return None
    if b"hvc1" in prefix or b"hev1" in prefix:
        label = "H.265"
    elif b"avc1" in prefix or b"avc3" in prefix:
        label = "H.264"
    codec = {"H.264": "h264", "H.265": "h265"}.get(label, "mp4")
    return {
        "url": url, "ext": "mp4", "format_id": "channels-" + codec,
        "vcodec": codec, "quality": label if codec != "mp4" else "MP4",
        **_track_size(prefix), "duration": _movie_duration(prefix),
        "filesize": int(size) if size.isdecimal() and len(size) <= 20 else None, "http_headers": _MEDIA_HEADERS,
    }


def _obj(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


async def _verified_formats(candidates: list[tuple[Any, str]]) -> list[dict]:
    urls = {}
    for value, label in candidates:
        if url := _cdn_url(value):
            urls.setdefault(url, label)
    if not urls:
        return []
    async with httpx.AsyncClient(timeout=8) as client:
        checked = await asyncio.gather(*(_probe_format(client, url, label) for url, label in urls.items()))
    return sorted((item for item in checked if item), key=lambda item: item["vcodec"] != "h264")


async def _read_official(share_id: str) -> tuple[dict, str]:
    try:
        official = _obj(await _official_feed(share_id))
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 429:
            return {}, "limited"
        if exc.response.status_code < 500:
            return {}, "restricted"
        return {}, "official_network"
    except (httpx.HTTPError, OSError):
        return {}, "official_network"
    except ValueError:
        return {}, "official_reply"
    if _obj(official.get("errMsg")).get("type") not in (None, 0, "0"):
        return {}, "restricted"
    if not isinstance(official.get("feedInfo"), dict):
        return {}, "official_reply"
    return official, ""


async def _read_public(short_url: str, nickname: str) -> tuple[dict, list[dict], str]:
    try:
        extra = await _public_feed(short_url)
    except (httpx.HTTPError, OSError):
        return {}, [], "provider_network"
    except ValueError:
        return {}, [], "provider_empty"
    provided = _obj(extra.get("author")).get("name")
    identity = channels_share_id(short_url)
    if ((nickname and provided and nickname != provided) or
            any(extra.get(k) and channels_share_id(extra[k]) != identity for k in ("share_url", "page_url"))):
        return {}, [], "mismatch"
    candidates = [(extra.get("video_url"), "MP4")]
    variants = extra.get("formats")
    if isinstance(variants, list):
        for item in variants[:4]:
            if isinstance(item, dict):
                candidates.append((item.get("url"), str(item.get("codec") or item.get("label") or "MP4")))
    formats = await _verified_formats(candidates)
    if any(_cdn_url(url) for url, _ in candidates):
        failure = "media"
    elif extra.get("incomplete") is True and not any(url for url, _ in candidates):
        failure = "provider_cover_only"
    else:
        failure = "provider_empty"
    return extra, formats, "" if formats else failure


async def parse_channels(share_id: str, *, allow_public: bool | None = None) -> dict:
    short_url = "https://weixin.qq.com/sph/" + share_id
    official, failure = await _read_official(share_id)
    feed = _obj(official.get("feedInfo"))
    author = _obj(official.get("authorInfo"))
    candidates = [
        (_obj(feed.get("h264VideoInfo")).get("videoUrl"), "H.264"),
        (feed.get("videoUrl"), "MP4"),
        (_obj(feed.get("h265VideoInfo")).get("videoUrl"), "H.265"),
    ]
    formats = await _verified_formats(candidates)
    mode = public_resolver_mode()
    if not formats and not failure:
        failure = "media" if any(value for value, _ in candidates) else "no_video"
    use_public = (failure in {"no_video", "media", "official_network"}
                  and ((mode == "auto" and allow_public is not False)
                       or (mode == "ask" and allow_public is True)))
    extra = {}
    if use_public:
        extra, formats, failure = await _read_public(short_url, author.get("nickname", ""))
    cover = _cdn_url(feed.get("coverUrl"), image=True) or _cdn_url(extra.get("cover_url"), image=True)
    if failure == "provider_cover_only" and not cover:
        failure = "provider_empty"
    description = str(feed.get("description") or extra.get("title") or "").strip()
    return {
        "platform": "wechat_channels", "source": short_url,
        "duration": formats[0].get("duration") if formats else None,
        "wechat_resolver": "public" if use_public else "official",
        "title": description.splitlines()[0][:90] if description else "微信视频号作品",
        "desc": description, "thumbnail": cover,
        "uploader": str(author.get("nickname") or _obj(extra.get("author")).get("name") or ""),
        "avatar": _cdn_url(author.get("headImgUrl") or _obj(extra.get("author")).get("avatar"), image=True),
        "digg_count": feed.get("likeCountFmt"), "comment_count": feed.get("commentCountFmt"),
        "share_count": feed.get("forwardCountFmt"), "collect_count": feed.get("favCountFmt"),
        "url": formats[0]["url"] if formats else "", "formats": formats, "http_headers": _MEDIA_HEADERS,
        "preview_url": _PREVIEW + share_id,
        **({"wechat_error": failure, "public_attempted": use_public} if failure else {}),
    }
