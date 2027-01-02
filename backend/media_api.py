from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import errno
import http.cookiejar
import http.client
import json
import math
import mimetypes
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from backend import __version__, engines
from backend.api_docs import DOWNLOAD_BODY, PARSE_BODY, URL_BODY
from backend.cookies import cookie_header_for_url, load_cookies, ytdlp_cookiefile
from backend.download_names import attachment_header, download_filename
from backend.douk_adapter import fetch_douyin_detail
from backend.ffmpeg import ffmpeg_path
from backend.live_api import _safe_urlopen
from backend.member_downloads import charge_download
from backend.materials.catalog import CATALOG, identify
from backend.materials.errors import LiveShare, ParseError
from backend.sharing import (MAX_FILE_BYTES, MAX_METADATA_BYTES, member, remember_media, require_grant,
                             shared, source_domain, valid_source)
from backend.paths import BUNDLED, DOUK_VENDOR
from backend.site_youtube import video_id as youtube_video_id, youtube_preview_response
from backend.wechat import _cdn_url, channels_preview_response, channels_share_id, parse_channels

router = APIRouter(tags=["作品与下载"])


_CACHE_TTL = 120.0
_SITE_CACHE_ENTRY_BYTES = 256 * 1024
_cache: dict[str, tuple[Any, float]] = {}
_executor = concurrent.futures.ThreadPoolExecutor(max_workers=2 if shared() else 4)
# All temporary media builds share one worker in the invitation service.
_download_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1 if shared() else 2)
_DOWNLOAD_JOB_TTL = 60 * 60
_download_jobs: dict[str, dict[str, Any]] = {}
_download_jobs_lock = threading.Lock()


def _read_metadata(response) -> bytes:
    if not shared():
        return response.read()
    data = response.read(MAX_METADATA_BYTES + 1)
    if len(data) > MAX_METADATA_BYTES:
        raise ValueError("作品信息过大，请尝试其他链接。")
    return data


def _prune_cache() -> None:
    cutoff = time.monotonic() - _CACHE_TTL
    for key in [key for key, (_, created) in _cache.items() if created <= cutoff]:
        del _cache[key]


def _cache_get(key: str):
    v = _cache.get(key)
    if v and (time.monotonic() - v[1]) < _CACHE_TTL:
        return v[0]
    if v:
        _cache.pop(key, None)
    return None


def _cache_put(key: str, val):
    _cache.pop(key, None)
    if len(_cache) >= (32 if shared() else 256):
        _cache.pop(next(iter(_cache)))
    _cache[key] = (val, time.monotonic())


def _steam_directory_item(owner, url):
    """Reuse a complete avatar or frame already returned in this account's recent Steam catalog."""
    if not re.fullmatch(r'https://store\.steampowered\.com/points/shop/app/\d+/reward/\d+', url):
        return None
    for key in reversed(list(_cache)):
        if not key.startswith(f'{owner}:parse:https://store.steampowered.com/points/shop/'):
            continue
        data = (_cache_get(key) or {}).get('data', {})
        if data.get('material') != 'steam':
            continue
        for item in data.get('entries', []):
            if item.get('avatar_file') and item.get('url') == url and item.get('cover'):
                from backend.materials.base import ImgInfo, VideoAuthor, VideoInfo
                from backend.materials.resolve import normalize
                image = item['cover']
                info = VideoInfo('', image, item['title'], images=[ImgInfo(image)], author=VideoAuthor(name='Steam'))
                return {'success': True, 'data': normalize(url, 'steam', info)}
    return None


def _pick_url(obj: Any) -> str:
    if isinstance(obj, dict):
        return _pick_url(obj.get("url_list") or obj.get("url") or "")
    if isinstance(obj, list) and obj:
        return _pick_url(obj[-1])
    if isinstance(obj, str):
        return obj
    return ""


def _positive(value: Any) -> int | float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return int(number) if number.is_integer() else number


def _resolution(item: dict) -> int | float:
    width, height = _positive(item.get("width")), _positive(item.get("height"))
    if height:
        return min(width, height) if width else height
    match = re.search(r"(?:^|[_ -])(4320|2160|1440|1080|720|540|480|360|240)[pP]?(?:$|[_ -])",
                      " ".join(str(item.get(key) or "") for key in ("quality", "format_id")))
    return int(match[1]) if match else 0


def _video_rank(item: dict) -> tuple:
    return (not item.get("watermarked"), _resolution(item), _positive(item.get("fps")) or 0,
            _positive(item.get("tbr")) or 0, _positive(item.get("filesize")) or 0)


def _douk_video_formats(video: dict, duration_ms: int | float) -> list[dict]:
    """Keep distinct encodings and bitrates, merging duplicate media addresses."""
    variants: dict[str, dict] = {}

    def add(address, key, quality, meta, codec=None, *, watermarked=False):
        url = _pick_url(address)
        if not url.startswith(("http://", "https://")):
            return
        play = address if isinstance(address, dict) else {}
        # Only the default stream can use the video's dimensions. Other tiers
        # sometimes have just a gear name, e.g. adapt_540_1.
        dimensions = video if key == "play_addr" and not (play.get("width") or play.get("height")) else play
        width = _positive(dimensions.get("width"))
        height = _positive(dimensions.get("height"))
        if url in variants:
            current = variants[url]
            if not current["height"] and height:
                current.update(width=width, height=height)
            if not current["filesize"] and _positive(play.get("data_size")):
                current.update(filesize=_positive(play["data_size"]), filesize_approx=None)
            return
        bitrate = _positive(meta.get("bit_rate")) or _positive(meta.get("bitrate"))
        size = _positive(play.get("data_size")) or _positive(meta.get("data_size"))
        hevc = any(meta.get(flag) in (True, 1, "1") for flag in ("is_bytevc1", "is_h265"))
        variants[url] = {
            "url": url, "format_id": "douk-" + key, "quality": str(quality),
            "width": width, "height": height, "fps": _positive(meta.get("FPS") or meta.get("fps")),
            "tbr": bitrate / 1000 if bitrate else None,  # kbps, like yt-dlp
            "filesize": size,
            "filesize_approx": round(bitrate * duration_ms / 8000) if not size and bitrate and duration_ms else None,
            "vcodec": codec or ("h265" if hevc else "h264"), "watermarked": watermarked,
        }

    # Bitrate rows usually carry more metadata than the default address.
    rates = video.get("bit_rate")
    for index, rate in enumerate(rates if isinstance(rates, list) else [rates], 1):
        if isinstance(rate, dict):
            add(rate.get("play_addr"), f"rate-{index}", rate.get("gear_name") or rate.get("quality_type") or "", rate)
    add(video.get("play_addr"), "play_addr", "default", video)
    add(video.get("play_addr_h264"), "play_addr_h264", "H.264", {}, "h264")
    add(video.get("play_addr_bytevc1"), "play_addr_bytevc1", "H.265", {}, "h265")
    add(video.get("play_addr_h265"), "play_addr_h265", "H.265", {}, "h265")
    add(video.get("download_addr"), "download_addr", "下载版本", {}, watermarked=True)
    return sorted(variants.values(), key=_video_rank, reverse=True)


_MEDIA_EXTENSIONS = {
    "application/mp4": ".mp4",
    "application/x-mpegts": ".ts",
    "application/x-mpegurl": ".m3u8",
    "application/vnd.apple.mpegurl": ".m3u8",
    "audio/aac": ".aac",
    "audio/wav": ".wav",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/mpeg": ".mp3",
    "audio/ogg": ".ogg",
    "audio/webm": ".webm",
    "image/jpeg": ".jpg",
    "image/apng": ".png",
    "image/heic": ".heic",
    "image/avif": ".avif",
    "image/webp": ".webp",
    "image/png": ".png",
    "image/gif": ".gif",
    "video/mp4": ".mp4",
    "video/mp2t": ".ts",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
}
_MEDIA_SUFFIXES = frozenset(_MEDIA_EXTENSIONS.values()) | {
    ".jpeg", ".mkv", ".m4v", ".avi", ".flv", ".mpeg", ".mpg", ".opus", ".flac", ".3gp", ".heic",
}


def _attachment_filename(
    title: str | None, media: str, target: str, default_extension: str = ".mp4", *,
    extension_hint: str = "", original_url: str = "",
) -> str:
    kind = media.split(";", 1)[0].strip().lower()
    extension = _MEDIA_EXTENSIONS.get(kind)
    if not extension and kind.startswith(("video/", "audio/", "image/")):
        extension = mimetypes.guess_extension(kind)
    if not extension:
        # Some CDNs serve media with a generic type or no Content-Type.
        for url in (target, original_url):
            suffix = Path(urllib.parse.unquote(urllib.parse.urlsplit(url).path)).suffix
            if suffix.lower() in _MEDIA_SUFFIXES:
                extension = suffix.lower()
                break
    if not extension and extension_hint.lower() in _MEDIA_SUFFIXES:
        extension = extension_hint.lower()
    return download_filename(title, extension or default_extension)


def _temp_area(prefix):
    parent = None
    if shared():
        from backend.invite_app import spool_path
        parent = spool_path() / 'jobs'
    return Path(tempfile.mkdtemp(prefix=prefix, dir=parent))


def _open_track(request, timeout=60):
    if shared():
        return _safe_urlopen(request, timeout=timeout)
    with _extractor_cookiefile(request.full_url) as cookiefile:
        if cookiefile:
            jar = http.cookiejar.MozillaCookieJar(cookiefile)
            jar.load(ignore_discard=True, ignore_expires=True)
            # Netscape exports use 0 for a session cookie; stdlib treats it as 1970.
            for cookie in jar:
                if cookie.expires == 0:
                    cookie.expires, cookie.discard = None, True
            return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar)).open(request, timeout=timeout)
    return urllib.request.urlopen(request, timeout=timeout)


def _build_gallery_archive(image_urls: list[str], title: str, site=None) -> tuple[Path, Path]:
    directory = _temp_area("x-download-gallery-")
    archive = directory / "images.zip"
    request_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    try:
        remaining = MAX_FILE_BYTES
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as bundle:
            for index, image_url in enumerate(image_urls[:100 if site else 50], start=1):
                headers = request_headers.copy()
                if not site or site.referer:
                    headers['Referer'] = site.referer if site else image_url
                request = urllib.request.Request(image_url, headers=headers)
                with (_safe_urlopen(request, timeout=30, site=site) if site else _open_track(request, timeout=60)) as response:
                    if site and response.headers.get('Content-Type', '').split(';')[0].lower() not in {
                            'image/png','image/gif','image/jpeg','image/webp','image/avif','image/heic','image/apng'}:
                        raise ValueError('来源没有返回图片。')
                    filename = _attachment_filename(
                        f"{index:02d} - {title}",
                        response.headers.get("content-type", ""),
                        response.geturl() or image_url,
                        default_extension=".jpg",
                        original_url=image_url,
                    )
                    with bundle.open(filename, "w") as output:
                        if not shared():
                            shutil.copyfileobj(response, output, length=128 * 1024)
                        else:
                            while chunk := response.read(128 * 1024):
                                remaining -= len(chunk)
                                if remaining < 0:
                                    raise RuntimeError('图集超过 1 GiB 上限。')
                                output.write(chunk)
        return archive, directory
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise


def _extract_aweme_id(url: str) -> str:
    m = re.search(r"(?:video|share/video)/(\d{19})", url)
    if m:
        return m.group(1)
    m = re.search(r"/(\d{19})", url)
    if m:
        return m.group(1)
    digits = re.findall(r"\d{19}", url)
    return digits[0] if digits else ""


_X_DOMAINS = re.compile(r"(^|\.)(x\.com|twitter\.com)$", re.IGNORECASE)
_INSTAGRAM_DOMAINS = re.compile(r"(^|\.)(instagram\.com)$", re.IGNORECASE)
_BILIBILI_DOMAINS = re.compile(r"(^|\.)(bilibili\.com|b23\.tv)$", re.IGNORECASE)
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_YOUTUBE_COOKIE_HELP = (
    "当前 YouTube Cookie 已失效或被 YouTube 拒绝，请重新导出 COOKIE；"
    "教程可查看 README.md 或 yt-dlp Wiki："
    "https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies"
)


def _is_douyin_source(url: str) -> bool:
    hostname = (urllib.parse.urlparse(_extract_url(url)).hostname or "").lower().rstrip(".")
    return hostname in {"douyin.com", "iesdouyin.com"} or hostname.endswith((".douyin.com", ".iesdouyin.com"))


def _is_x_source(url: str) -> bool:
    hostname = (urllib.parse.urlparse(_extract_url(url)).hostname or "").lower().rstrip(".")
    return bool(_X_DOMAINS.search(hostname))


def _normalize_x_status_url(url: str) -> str:
    source = _extract_url(url)
    parsed = urllib.parse.urlparse(source)
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not _X_DOMAINS.search(hostname):
        return source
    match = re.match(r"^/([^/]+)/status/(\d{2,20})(?:/(?:photo|video)/\d+)?/?$", parsed.path, re.IGNORECASE)
    if not match:
        return source
    username, status_id = match.groups()
    return f"https://x.com/{username}/status/{status_id}/"


def _extract_x_status_id(url: str) -> str:
    match = re.search(r"/(?:status|statuses)/(\d{2,20})(?:/|$)", urllib.parse.urlparse(_normalize_x_status_url(url)).path)
    return match.group(1) if match else ""


def _is_instagram_source(url: str) -> bool:
    hostname = (urllib.parse.urlparse(_extract_url(url)).hostname or "").lower().rstrip(".")
    return bool(_INSTAGRAM_DOMAINS.search(hostname))


def _normalize_instagram_post_url(url: str) -> str:
    source = _extract_url(url)
    parsed = urllib.parse.urlparse(source)
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not _INSTAGRAM_DOMAINS.search(hostname):
        return source
    match = re.match(r"^/(p|reel|tv)/([^/?#]+)/?$", parsed.path, re.IGNORECASE)
    if not match:
        return source
    kind, shortcode = match.groups()
    return f"https://www.instagram.com/{kind.lower()}/{shortcode}/"


def _is_bilibili_source(url: str) -> bool:
    hostname = (urllib.parse.urlparse(_extract_url(url)).hostname or "").lower().rstrip(".")
    return bool(_BILIBILI_DOMAINS.search(hostname))


def _friendly_error(url: str, error: Exception | str) -> str:
    if shared():
        # Only return known categories. Extractors may include signed URLs or headers in exceptions.
        message = str(error).lower()
        if "站点仅允许访问公网媒体地址" in message or "不能请求本机、内网或保留网段地址" in message:
            return "平台域名解析到了非公网地址，已停止连接。请管理员运行 x diagnose 检查 DNS。"
        if "fresh cookies" in message or "cookies are required" in message:
            return "平台要求登录验证，本站不使用个人 Cookie。请尝试其他公开作品。"
        problem = _download_problem(error if isinstance(error, Exception) else RuntimeError(message))
        hints = {
            "access_required": "来源平台要求登录或验证，本站只解析无需登录的公开内容。",
            "media_forbidden": "来源平台拒绝访问（HTTP 403），请确认作品允许公开访问。",
            "media_unavailable": "作品或所选清晰度已不可用，请检查原链接。",
            "media_rate_limit": "来源平台限制了请求频率，请稍后再试。",
            "media_network": "服务器未能连接来源平台，请管理员运行 x diagnose 检查网络。",
        }
        return hints.get(problem["error_code"], "未能获取公开媒体。若多个平台都失败，请管理员运行 x diagnose 检查网络。")
    message = _ANSI_ESCAPE.sub("", str(error)).strip()
    if re.search(r"\bHTTP Error (?:401|403|410|429)\b", message, re.I):
        problem = _download_problem(error if isinstance(error, Exception) else RuntimeError(message))
        return problem["phase"] + "。" + problem["error"]
    youtube_cookie_error = any(
        marker in message.lower()
        for marker in (
            "sign in to confirm you’re not a bot",
            "sign in to confirm you're not a bot",
            "use --cookies-from-browser or --cookies",
            "login_required",
            "the page needs to be reloaded",
            "this video is unavailable. error code: 152",
        )
    )
    if source_domain(url) in {"youtube.com", "youtu.be"} and youtube_cookie_error:
        return _YOUTUBE_COOKIE_HELP
    if re.search(r"https?://|authorization:|cookie:|[?&](?:sig|token|key)=", message, re.I):
        return "未能获取作品信息，请确认链接和访问权限后重试。"
    return message


def _media_headers(*sources: Any) -> dict[str, str]:
    allowed = {"referer", "user-agent", "origin"}
    merged: dict[str, str] = {}
    for source in sources:
        if not isinstance(source, dict):
            continue
        for key, value in source.items():
            if key.lower() in allowed and isinstance(value, str) and "\r" not in value and "\n" not in value:
                merged[key.title()] = value
    return merged


def _extract_url(text: str) -> str:
    match = re.search(r"https?://[^\s]+", text)
    return match.group(0).rstrip("，。！？,.;!?)）]") if match else text.strip()


def _submitted_source(text: str) -> str:
    """Normalize a work before caching, extraction or a later audio/video merge."""
    url = _extract_url(text.strip())
    if shared():
        # Check the URL before normalization can discard credentials or a port.
        if not valid_source(url):
            return url  # The endpoint will reject it without contacting any platform.
        if key := youtube_video_id(url):
            return "https://youtu.be/" + key
        if share_id := channels_share_id(url):
            return "https://weixin.qq.com/sph/" + share_id
    try:
        return _normalize_instagram_post_url(_normalize_x_status_url(url))
    except ValueError:
        return ""


def _resolve_douyin_url(url: str) -> str:
    request = urllib.request.Request(
        _extract_url(url),
        headers={"User-Agent": "Mozilla/5.0"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.geturl()


def _map_douk_detail(url: str, data: dict) -> dict:
    author = data.get("author") or {}
    if not isinstance(author, dict):
        author = {}
    stats = data.get("statistics") or {}
    if not isinstance(stats, dict):
        stats = {}
    video = data.get("video") or {}
    if not isinstance(video, dict):
        video = {}
    music = data.get("music") or {}
    if not isinstance(music, dict):
        music = {}
    duration_ms = _positive(video.get("duration") or data.get("duration")) or 0

    formats = _douk_video_formats(video, duration_ms)
    video_url = formats[0]["url"] if formats else ""

    image_urls = [
        image_url
        for image in data.get("images") or []
        if isinstance(image, dict) and (image_url := _pick_url(image))
    ]
    audio_url = _pick_url(music.get("play_url"))
    if not video_url:
        formats = [{"url": image_url, "quality": "image"} for image_url in image_urls]

    share_info = data.get("share_info") or {}
    if not isinstance(share_info, dict):
        share_info = {}
    description = data.get("desc") or share_info.get("share_title") or ""
    thumb = _pick_url(video.get("dynamic_cover")) or _pick_url(video.get("cover"))
    avatar = (
        _pick_url(author.get("avatar_larger"))
        or _pick_url(author.get("avatar_medium"))
        or _pick_url(author.get("avatar_thumb"))
        or _pick_url(author.get("avatar_300x300"))
        or _pick_url(author.get("avatar_168x168"))
        or author.get("avatar_url")
        or ""
    )
    author_share = author.get("share_info") or {}
    if not isinstance(author_share, dict):
        author_share = {}
    sec_uid = author.get("sec_uid") or ""
    profile_url = author_share.get("share_url") or (
        f"https://www.douyin.com/user/{urllib.parse.quote(str(sec_uid), safe='')}"
        if sec_uid
        else ""
    )
    duration = duration_ms
    if isinstance(duration, (int, float)) and duration > 1000:
        duration /= 1000
    return {
        "title": description,
        "desc": description,
        "thumbnail": thumb,
        "duration": duration,
        "uploader": author.get("nickname") or "",
        "unique_id": author.get("unique_id") or author.get("short_id") or "",
        "uid": author.get("uid") or "",
        "sec_uid": sec_uid,
        "avatar": avatar,
        "author_signature": author.get("signature") or author_share.get("share_desc") or "",
        "profile_url": profile_url,
        "platform": "Douyin",
        "play_count": stats.get("play_count"),
        "digg_count": stats.get("digg_count"),
        "comment_count": stats.get("comment_count"),
        "collect_count": stats.get("collect_count"),
        "share_count": stats.get("share_count"),
        "url": video_url or (image_urls[0] if image_urls else ""),
        "source": url,
        "type": "image" if image_urls else "video",
        "images": image_urls,
        "audio_url": audio_url,
        "audio_title": music.get("title") or music.get("author") or "图集背景音乐",
        "video_data": video,
        "fallbackUrl": video_url,
        "formats": formats,
    }


async def _douk_parse(url: str) -> dict:
    detail_id = _extract_aweme_id(url)
    resolved_url = url
    if not detail_id:
        loop = asyncio.get_running_loop()
        resolved_url = await loop.run_in_executor(_executor, _resolve_douyin_url, url)
        detail_id = _extract_aweme_id(resolved_url)
    if not detail_id:
        raise RuntimeError("无法从抖音链接提取作品 ID")
    cookie = load_cookies().get("douyin_cookie") or ""
    data = await fetch_douyin_detail(detail_id, cookie)
    detail = _map_douk_detail(resolved_url, data)
    formats = detail["formats"]
    resolutions = {_resolution(f) for f in formats if not f.get("watermarked")}
    if detail["images"] or len(resolutions - {0}) >= 2:
        return detail

    # Two encodings or a watermarked copy need not mean two resolutions.
    # Limit the extra wait when a usable direct link is already available.
    try:
        pending = asyncio.get_running_loop().run_in_executor(_executor, _ytdlp_extract, resolved_url)
        alternate = await asyncio.wait_for(pending, timeout=5 if formats else None)
    except Exception:
        return detail
    seen = {f["url"] for f in formats}
    for item in alternate.get("formats") or []:
        media_url = item.get("url")
        if not media_url or media_url in seen or item.get("vcodec") == "none":
            continue
        if item.get("acodec") == "none" and not item.get("format_id"):
            continue
        seen.add(media_url)
        formats.append(item)
    if formats:
        formats.sort(key=_video_rank, reverse=True)
        best = formats[0]
        detail.update(url=best["url"], fallbackUrl=best["url"], http_headers=best.get("http_headers") or {})
    return detail


_KUAISHOU_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
)


def _kuaishou_photo_state(value: Any) -> dict:
    if isinstance(value, dict):
        photo = value.get("photo")
        if isinstance(photo, dict) and photo:
            return photo
        for child in value.values():
            if result := _kuaishou_photo_state(child):
                return result
    elif isinstance(value, list):
        for child in value:
            if result := _kuaishou_photo_state(child):
                return result
    return {}


def _kuaishou_extract(url: str) -> dict:
    source = _extract_url(url)
    photo_id_match = re.search(
        r"/(?:short-video|fw/photo)/([0-9A-Za-z_-]+)",
        urllib.parse.urlparse(source).path,
        re.IGNORECASE,
    )
    request_url = (
        f"https://www.kuaishou.com/short-video/{photo_id_match.group(1)}"
        if photo_id_match
        else source
    )
    request = urllib.request.Request(
        request_url,
        headers={
            "User-Agent": _KUAISHOU_MOBILE_UA,
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": "https://www.kuaishou.com/",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        page = _read_metadata(response).decode(response.headers.get_content_charset() or "utf-8", "replace")
        resolved_url = response.geturl()

    state_match = re.search(
        r"window\.INIT_STATE\s*=\s*(\{.*?\})\s*;?\s*</script>",
        page,
        re.DOTALL | re.IGNORECASE,
    )
    if not state_match:
        raise RuntimeError("快手页面未返回作品数据，请确认链接可访问后重试")
    try:
        state = json.loads(state_match.group(1))
    except json.JSONDecodeError as error:
        raise RuntimeError("快手作品数据格式发生变化，请稍后重试") from error
    photo = _kuaishou_photo_state(state)
    if not photo:
        raise RuntimeError("未在快手页面中找到作品信息，作品可能已删除或不可见")

    request_headers = {
        "Referer": "https://www.kuaishou.com/",
        "User-Agent": _KUAISHOU_MOBILE_UA,
    }
    formats: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    adaptation_sets = (photo.get("manifest") or {}).get("adaptationSet") or []
    for adaptation in adaptation_sets:
        if not isinstance(adaptation, dict):
            continue
        for index, representation in enumerate(adaptation.get("representation") or []):
            if not isinstance(representation, dict):
                continue
            media_url = representation.get("url") or _pick_url(representation.get("backupUrl"))
            if not media_url or media_url in seen_urls:
                continue
            seen_urls.add(media_url)
            format_id = str(
                representation.get("id")
                or representation.get("qualityType")
                or len(formats) + index + 1
            )
            formats.append(
                {
                    "url": media_url,
                    "format_id": f"ks-{format_id}",
                    "quality": representation.get("qualityLabel")
                    or representation.get("qualityType")
                    or "",
                    "ext": "mp4",
                    "width": representation.get("width") or photo.get("width"),
                    "height": representation.get("height") or photo.get("height"),
                    "fps": representation.get("frameRate"),
                    "vcodec": representation.get("videoCodec") or "h264",
                    "acodec": "aac",
                    "tbr": representation.get("avgBitrate"),
                    "filesize": representation.get("fileSize"),
                    "http_headers": request_headers,
                }
            )

    if not formats:
        for item in photo.get("mainMvUrls") or []:
            media_url = _pick_url(item)
            if not media_url or media_url in seen_urls:
                continue
            seen_urls.add(media_url)
            formats.append(
                {
                    "url": media_url,
                    "format_id": f"ks-{len(formats) + 1}",
                    "quality": "原始画质",
                    "ext": "mp4",
                    "width": photo.get("width"),
                    "height": photo.get("height"),
                    "fps": (photo.get("ext_params") or {}).get("interval"),
                    "vcodec": "h264",
                    "acodec": "aac",
                    "http_headers": request_headers,
                }
            )
    formats.sort(
        key=lambda item: (
            max(item.get("width") or 0, item.get("height") or 0),
            item.get("filesize") or 0,
            item.get("tbr") or 0,
        ),
        reverse=True,
    )
    video_url = formats[0]["url"] if formats else ""
    if not video_url:
        raise RuntimeError("已找到快手作品信息，但没有可用的视频地址")

    duration = photo.get("duration") or 0
    if isinstance(duration, (int, float)) and duration > 1000:
        duration /= 1000
    user_eid = str(photo.get("userEid") or "")
    return {
        "title": photo.get("caption") or "快手作品",
        "desc": photo.get("caption") or "",
        "thumbnail": _pick_url(photo.get("coverUrls"))
        or _pick_url(photo.get("webpCoverUrls")),
        "duration": duration,
        "uploader": photo.get("userName") or "",
        "unique_id": user_eid,
        "uid": str(photo.get("userId") or ""),
        "avatar": photo.get("headUrl") or _pick_url(photo.get("headUrls")),
        "author_signature": "",
        "profile_url": (
            f"https://www.kuaishou.com/profile/{urllib.parse.quote(user_eid, safe='')}"
            if user_eid
            else ""
        ),
        "platform": "Kuaishou",
        "play_count": photo.get("viewCount"),
        "digg_count": photo.get("likeCount"),
        "comment_count": photo.get("commentCount"),
        "collect_count": None,
        "share_count": photo.get("shareCount") or photo.get("forwardCount"),
        "url": video_url,
        "http_headers": request_headers,
        "source": resolved_url or source,
        "type": "video",
        "images": [],
        "formats": formats,
    }


def _temporary_platform_cookiefile(raw_cookie: str, domain: str, base: str | None = None) -> Path | None:
    if not raw_cookie:
        return None
    if raw_cookie.lower().startswith("cookie:"):
        raw_cookie = raw_cookie.split(":", 1)[1].strip()

    # Browser Cookie headers are often less strict than SimpleCookie accepts.
    # Parse each name=value pair independently so one unusual value does not
    # invalidate the entire cookie header.
    parsed: dict[str, str] = {}
    cookie_name = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
    for part in raw_cookie.replace("\r", "").replace("\n", "").split(";"):
        name, separator, value = part.strip().partition("=")
        if separator and cookie_name.fullmatch(name):
            parsed[name] = value.strip().strip('"')
    if not parsed:
        return None

    handle = tempfile.NamedTemporaryFile(prefix="x-download-cookies-", suffix=".txt", delete=False)
    handle.close()
    path = Path(handle.name)
    jar = http.cookiejar.MozillaCookieJar(str(path))
    if base:
        try:
            jar.load(base, ignore_discard=True, ignore_expires=True)
        except Exception:
            path.unlink(missing_ok=True)
            raise
    for name, value in parsed.items():
        jar.set_cookie(
            http.cookiejar.Cookie(
                version=0,
                name=name,
                value=value,
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=True,
                domain_initial_dot=True,
                path="/",
                path_specified=True,
                secure=True,
                expires=None,
                discard=True,
                comment=None,
                comment_url=None,
                rest={},
                rfc2109=False,
            )
        )
    try:
        jar.save(ignore_discard=True, ignore_expires=True)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path


@contextlib.contextmanager
def _extractor_cookiefile(source: str):
    if shared():
        yield None
        return
    cookiefile = ytdlp_cookiefile()
    domain = ".douyin.com" if _is_douyin_source(source) else ".tiktok.com" if source_domain(source) == "tiktok.com" else ""
    raw = load_cookies().get("douyin_cookie" if domain == ".douyin.com" else "tiktok_cookie") if domain else ""
    temporary = _temporary_platform_cookiefile(raw, domain, cookiefile) if raw else None
    try:
        yield str(temporary) if temporary else cookiefile
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def _bilibili_extract(url: str) -> dict:
    source = _extract_url(url)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
        "Referer": "https://www.bilibili.com/",
        "Accept": "application/json,text/plain,*/*",
    }
    if bilibili_cookie := cookie_header_for_url("https://api.bilibili.com/"):
        headers["Cookie"] = bilibili_cookie
    if (urllib.parse.urlparse(source).hostname or "").lower().endswith("b23.tv"):
        with urllib.request.urlopen(urllib.request.Request(source, headers=headers), timeout=20) as response:
            source = response.geturl()
    match = re.search(r"/video/(BV[0-9A-Za-z]+|av\d+)", urllib.parse.urlparse(source).path, re.IGNORECASE)
    if not match:
        raise RuntimeError("无法从哔哩哔哩链接提取 BV/AV 号")
    video_id = match.group(1)
    identity = {"bvid": video_id} if video_id.lower().startswith("bv") else {"aid": video_id[2:]}

    def api(path: str, params: dict[str, Any]) -> dict:
        request = urllib.request.Request(
            f"https://api.bilibili.com{path}?{urllib.parse.urlencode(params)}",
            headers=headers,
        )
        with urllib.request.urlopen(request, timeout=25) as response:
            payload = json.loads(_read_metadata(response))
        if payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
            raise RuntimeError(payload.get("message") or "哔哩哔哩 API 返回异常")
        return payload["data"]

    detail = api("/x/web-interface/view", identity)
    parts = urllib.parse.parse_qs(urllib.parse.urlsplit(source).query).get("p", ["1"])
    if len(parts) != 1 or not parts[0].isdigit() or not 1 <= int(parts[0]) <= 10000:
        raise ValueError("哔哩哔哩分P编号无效")
    part = int(parts[0])
    pages = detail.get("pages") or []
    page = next((row for index, row in enumerate(pages, 1)
                 if isinstance(row, dict) and (row.get("page") or index) == part), None)
    if part != 1 and not page:
        raise ValueError("所选哔哩哔哩分P已不可用")
    page = page or {}
    cid = page.get("cid") or detail.get("cid")
    if not cid:
        raise RuntimeError("哔哩哔哩作品缺少 CID")
    play = api(
        "/x/player/playurl",
        {**identity, "cid": cid, "qn": 127, "fnval": 4048, "fourk": 1},
    )
    dash = play.get("dash") or {}
    audio_tracks = [item for item in dash.get("audio") or [] if isinstance(item, dict) and _pick_url(item.get("baseUrl") or item.get("base_url"))]
    audio_track = max(audio_tracks, key=lambda item: item.get("bandwidth") or 0, default={})
    audio_url = _pick_url(audio_track.get("baseUrl") or audio_track.get("base_url"))
    formats: list[dict[str, Any]] = []
    seen_tracks = set()
    for media in dash.get("video") or []:
        if not isinstance(media, dict):
            continue
        video_url = _pick_url(media.get("baseUrl") or media.get("base_url"))
        if not video_url:
            continue
        quality_id = int(_positive(media.get("id")) or _positive(media.get("height")) or 0)
        codec = str(media.get("codecs") or "").lower()
        codec_id = re.sub(r"[^a-z0-9_.-]", "", codec) or str(int(_positive(media.get("codecid")) or 0))
        bandwidth = int(_positive(media.get("bandwidth")) or 0)
        raw_fps = str(media.get("frameRate") or media.get("frame_rate") or "")
        try:
            numerator, separator, denominator = raw_fps.partition("/")
            fps = float(numerator) / float(denominator) if separator else float(numerator)
        except (TypeError, ValueError, ZeroDivisionError):
            fps = None
        # DASH quality IDs are shared between codecs. The download re-reads
        # the manifest, so keep the same track ID even if its order changes.
        fps = _positive(fps)
        track_id = f"bili-dash-{quality_id}-{codec_id}-{bandwidth}-{round((fps or 0) * 1000)}"
        if track_id in seen_tracks:
            continue
        seen_tracks.add(track_id)
        formats.append(
            {
                "url": video_url,
                "audio_url": audio_url,
                "format_id": track_id,
                "quality": "DASH",
                "ext": "mp4",
                "width": _positive(media.get("width")),
                "height": _positive(media.get("height")),
                "fps": fps,
                "vcodec": codec,
                "acodec": "none",
                "merge_audio": bool(audio_url),
                "tbr": bandwidth / 1000,
                "http_headers": _media_headers(headers),
            }
        )
    formats.sort(key=lambda f: (_resolution(f), f["fps"] or 0, f["vcodec"].startswith("avc"), f["tbr"]), reverse=True)
    if not formats and play.get("durl"):
        # The official API can return a muxed stream (or several sequential
        # segments) instead of DASH. The local engine handles both layouts.
        return _ytdlp_extract(source)
    if not formats:
        raise RuntimeError("哔哩哔哩 API 未返回可下载地址")
    owner = detail.get("owner") or {}
    stats = detail.get("stat") or {}
    cover = detail.get("pic") or ""
    if cover.startswith("//"):
        cover = "https:" + cover
    canonical_id = detail.get("bvid") or video_id
    return {
        "title": ((detail.get("title") or "哔哩哔哩视频") +
                  (f" · P{part} {page.get('part') or ''}".rstrip() if len(pages) > 1 else "")),
        "desc": detail.get("desc") or "",
        "thumbnail": cover,
        "duration": page.get("duration") or detail.get("duration") or 0,
        "uploader": owner.get("name") or "",
        "unique_id": owner.get("name") or "",
        "uid": str(owner.get("mid") or ""),
        "avatar": owner.get("face") or "",
        "author_signature": "",
        "profile_url": f"https://space.bilibili.com/{owner.get('mid')}" if owner.get("mid") else "",
        "platform": "BiliBili",
        "play_count": stats.get("view"),
        "digg_count": stats.get("like"),
        "comment_count": stats.get("reply"),
        "collect_count": stats.get("favorite"),
        "share_count": stats.get("share"),
        "url": formats[0]["url"],
        "http_headers": _media_headers(headers),
        "source": f"https://www.bilibili.com/video/{canonical_id}/" + (f"?p={part}" if part != 1 else ""),
        "formats": formats,
    }


def _instagram_extract(url: str) -> dict:
    source = _normalize_instagram_post_url(url)
    yt_dlp = engines.yt_dlp.load()
    options: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "nocolor": True,
        "skip_download": True,
        "logger": _MediaLog(),
        "socket_timeout": 30,
        "nocheckcertificate": not shared(),
    }
    if cookiefile := ytdlp_cookiefile():
        options["cookiefile"] = cookiefile
    with yt_dlp.YoutubeDL(options) as ydl:
        raw = ydl.get_info_extractor("Instagram").extract(source)
    if not isinstance(raw, dict):
        raise RuntimeError("Instagram 返回了无效的作品数据")
    entries = list(raw.get("entries") or [raw])
    images: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("formats"):
            continue
        thumbnails = entry.get("thumbnails") or []
        image_url = _pick_url(thumbnails) or entry.get("thumbnail") or ""
        if image_url and image_url not in images:
            images.append(image_url)
    if not images:
        return _ytdlp_extract(source)
    first = next((entry for entry in entries if isinstance(entry, dict)), {})
    channel = raw.get("channel") or first.get("channel") or ""
    uploader = raw.get("uploader") or first.get("uploader") or channel
    description = raw.get("description") or first.get("description") or ""
    return {
        "title": raw.get("title") or first.get("title") or "Instagram 图集",
        "desc": description,
        "thumbnail": images[0],
        "duration": 0,
        "uploader": uploader,
        "unique_id": channel,
        "uid": str(raw.get("uploader_id") or first.get("uploader_id") or ""),
        "avatar": "",
        "author_signature": "",
        "profile_url": f"https://www.instagram.com/{channel}/" if channel else "",
        "platform": "Instagram",
        "play_count": raw.get("view_count"),
        "digg_count": raw.get("like_count"),
        "comment_count": raw.get("comment_count"),
        "collect_count": None,
        "share_count": None,
        "url": images[0],
        "source": source,
        "type": "image",
        "images": images,
        "audio_url": "",
        "audio_title": "",
        "formats": [],
    }


def _x_extract(url: str) -> dict:
    """Use the installed X extractor's post data, retaining photos as well as MP4 variants."""
    source = _normalize_x_status_url(url)
    status_id = _extract_x_status_id(source)
    if not status_id:
        raise ValueError("请使用 X/Twitter 的公开作品链接。")
    options = {"quiet": True, "logger": _MediaLog(), "skip_download": True, "socket_timeout": 30,
               "cachedir": False, "retries": 1, "extractor_retries": 1}
    if cookiefile := ytdlp_cookiefile():
        options["cookiefile"] = cookiefile
    with engines.yt_dlp.load().YoutubeDL(options) as ydl:
        extractor = ydl.get_info_extractor("Twitter")
        # The pinned engine normally discards images and may follow external cards.
        # Read the post itself once. Never resolve links in the post text.
        extractor.initialize()
        status = extractor._extract_status(status_id)
    if not isinstance(status, dict) or str(status.get("id_str") or status.get("id") or status_id) != status_id:
        raise RuntimeError("X 未返回该作品")

    def media_url(value, host):
        if (isinstance(value, str) and value.startswith("https://" + host + "/") and len(value) < 8192
                and not re.search(r"[\s\\\x00-\x1f]", value)):
            return value
        return ""

    user = status.get("user") if isinstance(status.get("user"), dict) else {}
    name = user.get("screen_name") or ""
    images, formats = [], []
    seen = set()
    cover, duration = "", 0
    entities = status.get("extended_entities") or status.get("entities") or {}
    for index, item in enumerate((entities.get("media") or [])[:16], 1):
        if not isinstance(item, dict):
            continue
        image = media_url(item.get("media_url_https"), "pbs.twimg.com")
        if item.get("type") == "photo":
            if image and image not in images:
                images.append(image)
            continue
        video = item.get("video_info") or {}
        cover = cover or image
        duration = duration or (_positive(video.get("duration_millis")) or 0) / 1000
        for variant in video.get("variants") or []:
            if not isinstance(variant, dict) or variant.get("content_type") != "video/mp4":
                continue
            target = media_url(variant.get("url"), "video.twimg.com")
            if not target or target in seen:
                continue
            seen.add(target)
            size = re.search(r"/(\d{2,5})x(\d{2,5})/", urllib.parse.urlsplit(target).path)
            bitrate = _positive(variant.get("bitrate"))
            formats.append({"url": target, "format_id": f"x-{index}-{len(formats) + 1}", "ext": "mp4",
                            "quality": "MP4", "width": int(size[1]) if size else None,
                            "height": int(size[2]) if size else None, "tbr": bitrate / 1000 if bitrate else None})
    formats.sort(key=_video_rank, reverse=True)
    text = status.get("full_text") or status.get("text") or ""
    return {
        "source": source, "platform": "Twitter", "title": text or "X/Twitter 作品", "desc": text,
        "thumbnail": cover or (images[0] if images else ""), "duration": duration,
        "uploader": user.get("name") or name, "unique_id": name, "uid": user.get("id_str") or "",
        "avatar": media_url(user.get("profile_image_url_https"), "pbs.twimg.com"),
        "author_signature": user.get("description") or "", "profile_url": f"https://x.com/{name}" if name else "",
        "play_count": status.get("view_count"), "digg_count": status.get("favorite_count"),
        "comment_count": status.get("reply_count"), "collect_count": status.get("bookmark_count"),
        "share_count": status.get("retweet_count"), "images": images, "formats": formats,
        "type": "video" if formats else "image", "url": formats[0]["url"] if formats else (images[0] if images else ""),
    }


def _ytdlp_extract(url: str) -> dict:
    url = _normalize_x_status_url(url)
    url = _normalize_instagram_post_url(url)
    yt_dlp = engines.yt_dlp.load()
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "nocolor": True,
        "skip_download": True,
        "logger": _MediaLog(),
        "socket_timeout": 30,
        "nocheckcertificate": not shared(),
        "noplaylist": True,
        "playlistend": 1,
    }
    if shared():
        ydl_opts.update(noplaylist=True, cachedir=False, playlistend=1, retries=1, extractor_retries=1)
    with _extractor_cookiefile(url) as cookiefile:
        if cookiefile:
            ydl_opts["cookiefile"] = cookiefile
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    if not info:
        return {}
    # Some post URLs return a one-entry playlist even with noplaylist enabled.
    # Keep the same first entry that the downloader's playlistend=1 will save.
    for _ in range(3):
        if info.get("_type") not in {"playlist", "multi_video"}:
            break
        info = next((row for row in info.get("entries") or [] if isinstance(row, dict)), {})
    if not info:
        return {}
    common_headers = _media_headers(info.get("http_headers"))
    formats = []
    for item in info.get("formats") or [info]:
        media_url = item.get("url") or ""
        if not media_url.startswith(("http://", "https://")):
            continue
        if item.get("has_drm") is True or (item.get("vcodec") == "none" and item.get("acodec") == "none"):
            continue  # Storyboards and other auxiliary formats.
        note = str(item.get("format_note") or "")
        if re.search(r"\bunplayable\b", note, re.IGNORECASE) or item.get("vcodec") == "bytevc2":
            continue
        format_id = str(item.get("format_id") or "")
        protocol = str(item.get("protocol") or "").lower()
        if protocol.startswith("m3u8") or urllib.parse.urlsplit(media_url).path.lower().endswith(".m3u8"):
            delivery = "hls"
        elif item.get("fragments") or protocol not in ("", "http", "https"):
            delivery = "segments"
        else:
            delivery = "direct"
        if delivery != "direct" and not re.fullmatch(r"[0-9A-Za-z_.-]+", format_id):
            continue  # A playlist alone is not a downloadable video file.
        formats.append({
            "url": media_url, "format_id": format_id, "quality": note or format_id,
            "ext": item.get("ext") or "", "protocol": protocol, "delivery": delivery,
            "width": _positive(item.get("width")), "height": _positive(item.get("height")),
            "fps": _positive(item.get("fps")), "tbr": _positive(item.get("tbr")),
            "filesize": _positive(item.get("filesize")), "filesize_approx": _positive(item.get("filesize_approx")),
            "vcodec": item.get("vcodec"), "acodec": item.get("acodec"),
            "watermarked": "watermarked" in note.lower(),
            "http_headers": _media_headers(common_headers, item.get("http_headers")),
        })
    video_formats = [f for f in formats if f.get("vcodec") != "none"]
    has_audio = any(f.get("vcodec") == "none" and f.get("acodec") != "none" for f in formats)
    for item in video_formats:
        if item.get("acodec") == "none":
            item["merge_audio"] = has_audio and bool(re.fullmatch(r"[0-9A-Za-z_.-]+", item["format_id"]))
    preferred_url = info.get("url") or ""
    video_formats.sort(key=lambda f: (*_video_rank(f), f["url"] == preferred_url), reverse=True)
    selected_format = (video_formats or [{}])[0]
    best_url = selected_format.get("url", "")
    selected_headers = selected_format.get("http_headers", common_headers)
    return {
        "title": info.get("title") or info.get("fulltitle") or "",
        "desc": info.get("description") or "",
        "thumbnail": info.get("thumbnail") or "",
        "duration": info.get("duration") or 0,
        "uploader": info.get("uploader") or info.get("creator") or "",
        "unique_id": info.get("uploader_id") or "",
        "uid": info.get("channel_id") or info.get("uploader_id") or "",
        "avatar": info.get("uploader_avatar") or "",
        "author_signature": info.get("channel_follower_count_text") or "",
        "profile_url": info.get("uploader_url") or info.get("channel_url") or "",
        "platform": info.get("extractor") or info.get("extractor_key") or "",
        "play_count": info.get("view_count"),
        "digg_count": info.get("like_count"),
        "comment_count": info.get("comment_count"),
        "collect_count": (
            info.get("favourite_count")
            if info.get("favourite_count") is not None
            else info.get("favorite_count")
        ),
        "share_count": (
            info.get("share_count")
            if info.get("share_count") is not None
            else info.get("repost_count")
        ),
        "url": best_url,
        "http_headers": selected_headers,
        "source": url,
        "formats": video_formats,
    }


async def _parse_url(url: str) -> dict:
    if shared() and urllib.parse.urlsplit(url).hostname == 'v.douyin.com':
        from backend.materials.resolve import expand_douyin
        url = await expand_douyin(url)
    if shared() and (key := identify(url)):
        from backend.materials.resolve import resolve
        return await resolve(url, key)
    if share_id := channels_share_id(url):
        return await parse_channels(share_id)
    if source_domain(url) == "weixin.qq.com":
        raise ValueError("请使用视频号的公开分享链接。")
    url = _normalize_x_status_url(url)
    url = _normalize_instagram_post_url(url)
    if shared() and (key := youtube_video_id(url)):
        url = "https://youtu.be/" + key
    if _is_douyin_source(url):
        if shared() and not DOUK_VENDOR.exists():
            return await asyncio.get_running_loop().run_in_executor(_executor, _ytdlp_extract, url)
        try:
            return await _douk_parse(url)
        except Exception as douk_error:
            try:
                loop = asyncio.get_running_loop()
                return await loop.run_in_executor(_executor, _ytdlp_extract, url)
            except Exception as ytdlp_error:
                raise RuntimeError(
                    f"DouK-Downloader 解析失败：{douk_error}；"
                    f"yt-dlp 兜底失败：{ytdlp_error}"
                ) from douk_error
    if source_domain(url) in {"kuaishou.com", "kuaishou.cn", "gifshow.com", "kwai.com"}:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_executor, _kuaishou_extract, url)
    if _is_bilibili_source(url):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_executor, _bilibili_extract, url)
    if _is_instagram_source(url):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_executor, _instagram_extract, url)
    loop = asyncio.get_running_loop()
    extractor = _x_extract if _is_x_source(url) else _ytdlp_extract
    return await loop.run_in_executor(_executor, extractor, url)


@router.get("/api/health")
async def health_check():
    cookies = load_cookies()
    return {
        "ok": True,
        "version": __version__,
        "desktop": BUNDLED and not shared(),
        "yt_dlp": engines.yt_dlp.available,
        "streamlink": engines.streamlink.available,
        "resolver_mode": "local",
        "wechat_public": False,
        "wechat_mode": "official",
        "wechat_provider": None,
        "ffmpeg": ffmpeg_path() is not None,
        "douk_downloader": DOUK_VENDOR.exists(),
        "douyin_cookie": bool(cookies.get("douyin_cookie")),
        "tiktok_cookie": bool(cookies.get("tiktok_cookie")),
        "ytdlp_cookies_file": bool(ytdlp_cookiefile()),
    }


@router.post("/api/parse", openapi_extra=PARSE_BODY)
@router.post("/api/info", openapi_extra=URL_BODY)
async def parse_media(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"success": False, "error": "Invalid JSON"}, status_code=400)

    if not isinstance(body, dict) or not isinstance(body.get("url"), str):
        return JSONResponse({"success": False, "error": "请输入作品链接"}, status_code=400)
    url = _submitted_source(body["url"])
    if not url:
        return JSONResponse({"success": False, "error": "url is required"}, status_code=400)

    owner = member(request)
    if owner and not valid_source(url):
        return JSONResponse({'success':False, 'error':'请粘贴支持平台的公开作品页面链接。'}, status_code=400)
    share_id = channels_share_id(url)
    if owner and not share_id and source_domain(url) == "weixin.qq.com":
        return JSONResponse({"success": False, "error_code": "wechat_invalid_share",
                             "error": "请粘贴视频号作品的完整公开分享链接，通常包含 /sph/。"}, status_code=400)
    cache_key = "channels:" + share_id if share_id else "parse:" + url
    cache_key = f"{owner}:{cache_key}"
    if body.get("refresh") is True:
        _cache.pop(cache_key, None)
    cached = _cache_get(cache_key)
    if owner and not cached and body.get("refresh") is not True:
        cached = _steam_directory_item(owner, url)
    if cached is not None:
        remember_media(request, cached["data"])
        return JSONResponse(cached)

    try:
        data = await _parse_url(url)
    except LiveShare as exc:
        return JSONResponse({'success': False, 'error_code': 'douyin_live_share', 'live_source': exc.room,
                             'error': str(exc)}, status_code=422)
    except ParseError as exc:
        return JSONResponse({'success': False, 'error_code': 'material_' + exc.reason,
                             'error': str(exc)}, status_code=422)
    except Exception as e:
        if preview := channels_preview_response(url):
            return preview
        if owner and (preview := await youtube_preview_response(url, str(e))):
            return preview
        hint = _friendly_error(url, e)
        status_code = 502
        if source_domain(url) in {"youtube.com", "youtu.be"} and hint == _YOUTUBE_COOKIE_HELP:
            status_code = 422
        elif _is_douyin_source(url):
            if not load_cookies().get("douyin_cookie"):
                hint = "尚未配置抖音 Cookie。" + ("请在应用菜单中选择「配置 Cookie…」。" if BUNDLED else "请使用启动脚本的 --reconfigure 选项。")
                status_code = 422
            elif "Fresh cookies" in hint:
                hint = "当前抖音 Cookie 已过期或未被抖音接受。请在本机检查配置。"
                status_code = 422
        if shared():
            hint = _friendly_error(url,e)
        return JSONResponse({"success": False, "error": hint}, status_code=status_code)

    if not data or not (data.get("url") or data.get("images") or data.get("assets") or data.get("entries")):
        if preview := channels_preview_response(url, detail=data):
            return preview
        if owner and (preview := await youtube_preview_response(url, 'no_public_formats')):
            return preview
        return JSONResponse({"success": False, "error": "未找到可播放的视频地址"}, status_code=400)

    result = {"success": True, "data": data}
    remember_media(request, data)
    response = JSONResponse(result)
    # Avoid retaining large metadata trees between requests on a small server.
    # Check the encoded body without making a second copy.
    if not shared() or len(response.body) <= _SITE_CACHE_ENTRY_BYTES:
        _cache_put(cache_key, result)
    return response


@router.post("/api/tkinfo", openapi_extra=URL_BODY)
async def parse_tiktok_legacy(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"success": False, "error": "Invalid JSON"}, status_code=400)
    if not isinstance(body, dict) or not isinstance(body.get("url"), str):
        return JSONResponse({"success": False, "error": "请输入作品链接"}, status_code=400)
    url = (body.get("url") or "").strip()
    if not url:
        return JSONResponse({"success": False, "error": "url is required"}, status_code=400)
    if member(request) and not valid_source(url):
        return JSONResponse({'success':False, 'error':'请输入支持平台的公开作品链接。'}, status_code=400)
    if source_domain(url) != "tiktok.com":
        return JSONResponse({"success": False, "error": "无法提取 TikTok 视频ID"}, status_code=400)
    try:
        data = await _parse_url(url)
    except Exception as e:
        return JSONResponse({"success": False, "error": f"TikTok 解析失败: {_friendly_error(url, e)}"}, status_code=500)
    if not data or not data.get("url"):
        return JSONResponse({"success": False, "error": "未找到视频播放地址"}, status_code=400)
    remember_media(request, data)
    return JSONResponse({"success": True, "data": data})


@router.post("/api/ytdlp", openapi_extra=URL_BODY)
async def parse_with_ytdlp(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"success": False, "error": "Invalid JSON"}, status_code=400)
    if not isinstance(body, dict) or not isinstance(body.get("url"), str):
        return JSONResponse({"success": False, "error": "请输入作品链接"}, status_code=400)
    url = _submitted_source(body["url"])
    if not url:
        return JSONResponse({"success": False, "error": "url is required"}, status_code=400)
    if member(request) and not valid_source(url):
        return JSONResponse({'success':False, 'error':'请输入支持平台的公开作品链接。'}, status_code=400)
    if _is_douyin_source(url):
        return JSONResponse({"success": False, "error": "抖音链接请使用 /api/info"}, status_code=400)
    try:
        if identify(url) or source_domain(url) in {"weixin.qq.com", "youtube.com", "youtu.be"}:
            return await parse_media(request)
        data = await _parse_url(url)
    except Exception as e:
        return JSONResponse({"success": False, "error": _friendly_error(url, e)}, status_code=422)
    if not data or not data.get("url"):
        return JSONResponse({"success": False, "error": "未找到可播放的视频地址"}, status_code=400)
    remember_media(request, data)
    return JSONResponse({"success": True, "data": data})


@router.post("/api/download", openapi_extra=URL_BODY)
async def download_media(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)
    if not isinstance(body, dict) or not isinstance(body.get("url"), str):
        return JSONResponse({"success": False, "error": "请输入作品链接"}, status_code=400)
    url = _submitted_source(body["url"])
    if not url:
        return JSONResponse({"error": "url is required"}, status_code=400)
    if member(request) and not valid_source(url):
        return JSONResponse({'success':False, 'error':'请输入支持平台的公开作品链接。'}, status_code=400)
    share_id = channels_share_id(url)
    if not share_id and source_domain(url) == "weixin.qq.com":
        return await parse_media(request)
    try:
        cached = _cache_get(f"{member(request)}:channels:" + share_id) if share_id else None
        data = cached["data"] if cached else await _parse_url(url)
    except Exception as e:
        return JSONResponse({"error": _friendly_error(url, e)}, status_code=502)
    if share_id and data.get("wechat_error"):
        return channels_preview_response(url, detail=data)
    video_url = data.get("url") or ""
    if not video_url:
        return JSONResponse({"error": "未找到可下载视频地址"}, status_code=400)
    selected_format = next(
        (item for item in data.get("formats") or [] if item.get("url") == video_url),
        {},
    )
    title = data.get("title") or data.get("desc") or "未命名作品"
    charge = charge_download(request, url, title)
    if isinstance(charge, JSONResponse):
        return charge
    merge_audio = selected_format.get("acodec") == "none" and selected_format.get("merge_audio", True)
    if selected_format.get("format_id") and (merge_audio or selected_format.get("delivery") in ("hls", "segments")):
        return charge.response(await _prepare_ytdlp_download(url, selected_format["format_id"], merge_audio=merge_audio, title=title))
    headers = data.get("http_headers") or {}
    return charge.response(await _proxy_stream(
        video_url,
        site=CATALOG.get(identify(url)) if shared() else None,
        download=True,
        filename=title,
        extension_hint="." + str(selected_format.get("ext") or ""),
        referer=headers.get("Referer"),
        user_agent=headers.get("User-Agent"),
        origin=headers.get("Origin"),
    ))


@router.get("/api/ytdlp-download")
async def download_ytdlp_format(
    request: Request,
    url: str = "",
    format_id: str = "",
    merge_audio: int = 0,
    title: str | None = None,
):
    source = url.strip()
    selected_format = format_id.strip()
    if not source.startswith("http://") and not source.startswith("https://"):
        return JSONResponse({"error": "unsupported url"}, status_code=400)
    if (channels_share_id(source) or not selected_format or selected_format.startswith('ytweb-')
            or not re.fullmatch(r"[0-9A-Za-z_.-]+", selected_format)):
        return JSONResponse({"error": "invalid format_id"}, status_code=400)
    if denied := require_grant(request, 'format:' + selected_format, source):
        return denied
    charge = charge_download(request, source, title)
    if isinstance(charge, JSONResponse):
        return charge
    return charge.response(await _prepare_ytdlp_download(source, selected_format, merge_audio=bool(merge_audio), title=title))


async def _build_temporary_file(build, *args):
    """Wait for a file builder without dropping ownership of its scratch directory."""
    pool = _download_executor if shared() else _executor
    pending = pool.submit(build, *args)
    try:
        return await asyncio.wrap_future(pending)
    except asyncio.CancelledError:
        # Cancel queued work. Running builders must finish before we remove their files.
        def discard(future):
            if not future.cancelled() and future.exception() is None:
                _, directory = future.result()
                shutil.rmtree(directory, ignore_errors=True)

        if not pending.cancel():
            pending.add_done_callback(discard)
        raise


@router.get("/api/gallery-download")
async def download_gallery(request: Request, source: str = "", title: str | None = None):
    if denied := require_grant(request, 'gallery', source):
        return denied
    source = _normalize_instagram_post_url(_normalize_x_status_url(_extract_url(source)))
    if not source or not (_is_douyin_source(source) or _is_x_source(source) or _is_instagram_source(source)
                          or channels_share_id(source) or (shared() and identify(source))):
        return JSONResponse({"error": "暂不支持打包此平台的图片"}, status_code=400)
    charge = None
    try:
        detail = await _parse_url(source)
        image_urls = [item for item in detail.get("images") or [] if isinstance(item, str) and item.startswith("http")]
        if not image_urls:
            return JSONResponse({"error": "该作品没有可下载的图片"}, status_code=404)
        title = title or detail.get("title") or detail.get("desc") or "未命名作品"
        charge = charge_download(request, source, title, 'gallery')
        if isinstance(charge, JSONResponse):
            return charge
        site = CATALOG.get(identify(source)) if shared() else None
        archive, directory = await _build_temporary_file(_build_gallery_archive, image_urls, title, site)
        charge.finish('ready')
        return FileResponse(
            archive,
            media_type="application/zip",
            headers={"Content-Disposition": attachment_header(download_filename(title, ".zip"))},
            background=BackgroundTask(shutil.rmtree, directory, ignore_errors=True),
        )
    except Exception as error:
        if charge is not None:
            charge.finish('failed')
        return JSONResponse({"error": f"图集打包失败：{_friendly_error(source, error)}"}, status_code=502)


@router.get("/api/stream")
@router.head("/api/stream")
async def stream_media(
    request: Request,
    url: Optional[str] = None,
    download: int = 0,
    filename: Optional[str] = None,
    ext: str = "",
    referer: Optional[str] = None,
    user_agent: Optional[str] = None,
    origin: Optional[str] = None,
):
    target = (url or request.query_params.get("url") or "").strip()
    if not target:
        return JSONResponse({"error": "url is required"}, status_code=400)
    if not target.startswith("http://") and not target.startswith("https://"):
        return JSONResponse({"error": "unsupported url"}, status_code=400)
    if denied := require_grant(request, 'media', target):
        return denied
    charge = None
    source = request.app.state.grants.source(member(request), 'media', target) if shared() else ''
    site = CATALOG.get(identify(source))
    if download:
        charge = charge_download(request, source, filename, 'asset' if site else 'video')
        if isinstance(charge, JSONResponse):
            return charge
    response = await _proxy_stream(
        target,
        method=request.method,
        download=bool(download),
        filename=filename,
        extension_hint="." + ext,
        referer=referer,
        user_agent=user_agent,
        origin=origin,
        byte_range=request.headers.get("range"),
        site=site,
    )
    return charge.response(response) if charge else response


async def _proxy_stream(
    target: str,
    download: bool = False,
    filename: str | None = None,
    referer: str | None = None,
    user_agent: str | None = None,
    origin: str | None = None,
    byte_range: str | None = None,
    opener: Any = None,
    method: str = "GET",
    extension_hint: str = "",
    site=None,
):
    safe_headers = _media_headers(
        {
            "Referer": referer or target,
            "User-Agent": user_agent
            or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Origin": origin or "",
        }
    )
    headers = {
        "User-Agent": safe_headers["User-Agent"],
        "Accept": "*/*",
        "Accept-Encoding": "identity",
        "Referer": safe_headers["Referer"],
    }
    if safe_headers.get("Origin"):
        headers["Origin"] = safe_headers["Origin"]
    if site:
        headers = {"User-Agent": "Mozilla/5.0", "Accept": "*/*", "Accept-Encoding": "identity"}
        if site.referer:
            headers["Referer"] = site.referer
    if shared() and _cdn_url(target):
        # Do not leak a temporary signed media URL as its own Referer.
        if referer != "https://channels.weixin.qq.com/":
            headers.pop("Referer", None)
        headers.pop("Origin", None)
    if byte_range and re.fullmatch(r"bytes=\d*-\d*", byte_range.strip(), re.IGNORECASE):
        headers["Range"] = byte_range.strip()

    def _open():
        req = urllib.request.Request(target, headers=headers, method=method)
        if site:
            return _safe_urlopen(req, timeout=60, site=site)
        if shared():
            return _safe_urlopen(req, timeout=60)
        if opener is not None:
            return opener.open(req, timeout=60)
        return _open_track(req, timeout=60)

    try:
        loop = asyncio.get_event_loop()
        resp = await loop.run_in_executor(_executor, _open)
    except urllib.error.HTTPError as e:
        e.close()
        return JSONResponse(_download_problem(e), status_code=e.code)
    except Exception as e:
        return JSONResponse(_download_problem(e), status_code=502)

    media = resp.headers.get("content-type", "video/mp4")
    kind = media.split(";", 1)[0].strip().lower()
    if kind.startswith("text/") or kind in {"application/json", "application/problem+json", "application/xml"}:
        resp.close()
        return JSONResponse({"error": "来源没有返回媒体文件，请重新解析。"}, status_code=415)
    if shared():
        if site and (kind.startswith('audio/') or kind in {'application/x-mpegurl', 'application/vnd.apple.mpegurl'} or
                     (kind.startswith('image/') and extension_hint.lower() in {'.mp4', '.mov', '.webm'})):
            resp.close()
            return JSONResponse({'error': '来源未返回所选媒体文件，请重新解析。'}, status_code=415)
        if not (kind.startswith(("video/", "audio/")) or kind in {
                "application/octet-stream", "binary/octet-stream", "application/mp4", "image/jpeg",
                "image/png", "image/webp", "image/gif", "image/avif", "image/heic", "image/apng", "application/x-mpegurl",
                "application/vnd.apple.mpegurl", "application/x-mpegts"}):
            resp.close()
            return JSONResponse({"error": "目标未返回可播放的媒体。"}, status_code=415)
    out_headers = {}
    for k in (
        "Content-Disposition",
        "Cache-Control",
        "Accept-Ranges",
        "Content-Range",
        "Content-Length",
    ):
        v = resp.headers.get(k)
        if v:
            out_headers[k] = v
    if shared():
        out_headers.pop('Content-Disposition', None)
        length = resp.headers.get('Content-Length') or '0'
        if not length.isdigit() or len(length)>20:
            resp.close()
            return JSONResponse({'error':'媒体长度无效。'},status_code=502)
        if download and int(length) > MAX_FILE_BYTES:
            resp.close()
            return JSONResponse({'error':'文件超过 1 GiB，请选择更低画质。'},status_code=413)
    if download:
        final_url = resp.geturl() if hasattr(resp, 'geturl') else target
        requested_name = _attachment_filename(
            filename, resp.headers.get('Content-Type', ''), final_url,
            extension_hint=extension_hint, original_url=target,
        )
        out_headers["Content-Disposition"] = attachment_header(requested_name)

    if method == "HEAD":
        resp.close()
        return Response(status_code=resp.status, media_type=media, headers=out_headers)

    def iter_chunks():
        remaining = MAX_FILE_BYTES
        received = 0
        length = resp.headers.get("Content-Length", "")
        expected = int(length) if length.isdigit() and len(length) <= 20 else None
        try:
            while True:
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                received += len(chunk)
                if shared() and download:
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise OSError('下载超过 1 GiB 上限。')
                yield chunk
            if expected is not None and received != expected:
                raise ConnectionError('媒体传输不完整')
        finally:
            resp.close()

    return StreamingResponse(
        iter_chunks(),
        status_code=getattr(resp, "status", 200),
        media_type=media,
        headers=out_headers,
    )


class _MediaLog:
    # The extractor may put signed URLs, headers or local paths in diagnostics.
    # Report a stable category at the API boundary instead of logging raw text.
    too_large = False

    def debug(self, message):
        # yt-dlp reports a Content-Length rejection through the logger and
        # returns without a file. Keep only that flag, never the original line.
        if 'larger than max-filesize' in str(message):
            self.too_large = True

    warning = error = info = debug


def _download_problem(error: Exception) -> dict[str, str]:
    text = _ANSI_ESCAPE.sub("", str(error)).lower()
    match = re.search(r"\bhttp(?: error|/\d(?:\.\d)?)?[: ]+(\d{3})\b", text)
    code = getattr(error, "status", None) or getattr(error, "code", None)
    if code is None and match:
        code = int(match[1])
    if code == 401 or any(k in text for k in ("login_required", "sign in", "private video", "members-only", "requires authentication")):
        key, phase = "access_required", "来源平台要求登录或授权"
        hint = "请确认你有权保存该作品。服务器仅支持公开内容。" if shared() else "请在来源平台确认该作品允许你访问和保存，再重新解析。"
    elif code == 403:
        key, phase = "media_forbidden", "来源平台拒绝下载（HTTP 403）"
        hint = "下载地址可能已失效，或平台限制了下载。请确认作品允许保存，再重新解析或选择其他清晰度。"
    elif code in (404, 410) or 'requested format is not available' in text or '清晰度已经失效' in text:
        key, phase = "media_unavailable", "所选媒体或清晰度已不可用"
        hint = "请重新解析原作品，选择仍可用的清晰度。"
    elif code == 429:
        key, phase, hint = "media_rate_limit", "来源平台限制了请求频率", "请等一段时间再下载，避免连续重试。"
    elif (isinstance(error, OSError) and error.errno == errno.ENOSPC) or 'no space left on device' in text:
        key, phase = "storage_full", "磁盘可用空间不足"
        hint = "请联系管理员清理服务器空间。" if shared() else "请释放磁盘空间后重试。"
    elif '1 gib' in text or '下载文件超出限制' in text:
        key, phase, hint = "size_limit", "文件超过下载上限", "请选择更低的清晰度或更小的文件。"
    elif 'ffmpeg' in text or 'postprocessing:' in text:
        key, phase = "merge_failed", "音视频合并失败"
        hint = "请尝试带声音的清晰度，或检查 FFmpeg 是否可用。"
    elif (isinstance(error, (TimeoutError, ConnectionError, urllib.error.URLError, http.client.IncompleteRead)) or
          any(k in text for k in ("timed out", "connection reset", "connection refused", "content too short", "network is unreachable"))):
        key, phase, hint = "media_network", "连接媒体来源时中断", "请检查网络连接，稍后重新下载。"
    else:
        key, phase, hint = "download_failed", "下载未完成", "请重新解析作品并选择可用的清晰度。"
    return {"error_code": key, "phase": phase, "error": hint}


def _cached_download_detail(owner: int, source: str) -> dict | None:
    # A canonical source can differ from the submitted short link used as a cache key.
    for key in reversed(list(_cache)):
        if key.startswith(f"{owner}:"):
            detail = (_cache_get(key) or {}).get("data")
            if isinstance(detail, dict) and detail.get("source") == source:
                return detail
    return None


def _direct_signature(item: dict) -> tuple:
    return (*(item.get(key) or "" for key in ("ext", "vcodec", "acodec", "quality")),
            *(_positive(item.get(key)) or 0 for key in ("width", "height", "fps", "tbr")),
            bool(item.get("watermarked")))


def _select_direct_format(detail: dict, media_url: str, format_id: str = "", reference: dict | None = None) -> dict:
    choices = [row for row in detail.get("formats") or [] if isinstance(row, dict)]
    if detail.get("url") and not any(row.get("url") == detail["url"] for row in choices):
        choices.append({"url": detail["url"]})
    choices = [row for row in choices if isinstance(row.get("url"), str)
               and row["url"].startswith(("http://", "https://"))
               and row.get("delivery") not in {"hls", "segments"}
               and not urllib.parse.urlsplit(row["url"]).path.lower().endswith((".m3u8", ".mpd"))
               and row.get("vcodec") != "none" and not row.get("has_drm")
               and not (row.get("acodec") == "none" and row.get("merge_audio", True))]
    if reference is not None:
        selector = reference.get("format_id")
        choices = [row for row in choices if (not selector or row.get("format_id") == selector)
                   and _direct_signature(row) == _direct_signature(reference)]
    else:
        exact = [row for row in choices if row["url"] == media_url
                 and (not format_id or row.get("format_id") == format_id)]
        choices = exact or [row for row in choices if format_id and row.get("format_id") == format_id]
    if len(choices) != 1:
        raise RuntimeError("所选清晰度已经失效，请重新解析")
    selected = dict(choices[0])
    selected["http_headers"] = _media_headers(detail.get("http_headers"), selected.get("http_headers"))
    return selected


def _download_direct_file(source: str, media_url: str, format_id: str, directory: Path,
                          detail: dict | None = None, progress_callback=None) -> Path:
    detail = detail or asyncio.run(_parse_url(source))
    selected = _select_direct_format(detail, media_url, format_id)
    identity = _submitted_source(detail.get("source") or source)
    site = CATALOG.get(identify(source)) if shared() else None
    for attempt in range(2):
        output = None
        try:
            headers = {"User-Agent": "Mozilla/5.0", "Accept": "*/*", "Accept-Encoding": "identity",
                       **selected.get("http_headers", {})}
            request = urllib.request.Request(selected["url"], headers=headers)
            with (_safe_urlopen(request, timeout=60, site=site) if site else _open_track(request)) as response:
                kind = response.headers.get("Content-Type", "application/octet-stream").split(";")[0].strip().lower()
                if not (kind.startswith("video/") or kind in {"application/mp4", "application/octet-stream", "binary/octet-stream"}):
                    raise RuntimeError("来源没有返回完整视频文件，请重新解析")
                raw_length = response.headers.get("Content-Length")
                if raw_length is not None and (not raw_length.isdigit() or len(raw_length) > 20):
                    raise ConnectionError("媒体长度无效")
                total = int(raw_length) if raw_length is not None else 0
                if response.status == 206:
                    match = re.fullmatch(r"bytes 0-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                    if not match or int(match[1]) + 1 != int(match[2]) or (total and total != int(match[2])):
                        raise ConnectionError("媒体传输不完整")
                    total = int(match[2])
                if shared() and total > MAX_FILE_BYTES:
                    raise RuntimeError("下载文件超出限制：1 GiB")
                name = _attachment_filename("video", kind, response.geturl(),
                                            extension_hint="." + str(selected.get("ext") or ""))
                output = directory / name
                downloaded = 0
                started = time.monotonic()
                with output.open("wb") as saved:
                    while chunk := response.read(256 * 1024):
                        downloaded += len(chunk)
                        if shared() and downloaded > MAX_FILE_BYTES:
                            raise RuntimeError("下载文件超出限制：1 GiB")
                        saved.write(chunk)
                        if progress_callback:
                            speed = downloaded / max(time.monotonic() - started, .001)
                            progress_callback(dict(status="downloading", phase="正在下载视频", track="视频",
                                percent=round(min(downloaded / total, 1) * 95, 1) if total else 0,
                                downloaded_bytes=downloaded, total_bytes=total, speed=speed,
                                eta=max(total - downloaded, 0) / speed if total else None))
                if not downloaded or (raw_length is not None and downloaded != total) or (total and downloaded != total):
                    raise ConnectionError("媒体传输不完整")
            return output
        except Exception as error:
            if output:
                output.unlink(missing_ok=True)
            problem = _download_problem(error)["error_code"]
            expired = getattr(error, "code", None) in {403, 410}
            if isinstance(error, urllib.error.HTTPError):
                error.close()
            if attempt or (not expired and problem != "media_network"):
                raise
            if expired:
                refreshed = asyncio.run(_parse_url(source))
                if _submitted_source(refreshed.get("source") or source) != identity:
                    raise RuntimeError("所选清晰度已经失效") from None
                selected = _select_direct_format(refreshed, media_url, format_id, selected)
            if progress_callback:
                progress_callback(dict(status="downloading", phase="正在重新解析并下载" if expired else "连接中断，正在重新下载",
                                       refreshed=expired, percent=0, downloaded_bytes=0, total_bytes=0, speed=None, eta=None))
    raise RuntimeError("未取得完整视频文件")


def _download_ytdlp_file(
    source: str,
    format_id: str,
    merge_audio: bool,
    directory: Path,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> Path:
    yt_dlp = engines.yt_dlp.load()
    ffmpeg = ffmpeg_path()
    if merge_audio and not ffmpeg:
        raise RuntimeError("该清晰度需要合并音频，请先安装 ffmpeg")
    selector = f"{format_id}+bestaudio/{format_id}[acodec!=none]" if merge_audio else format_id
    completed_tracks = 0
    started_work = None
    final_files: list[str] = []

    def work_identity(info):
        return info.get("extractor_key") or info.get("extractor"), info.get("id")

    def same_work(info, *, incomplete=False):
        if started_work and not incomplete and work_identity(info) != started_work:
            raise RuntimeError("所选清晰度已经失效")

    def progress_hook(status: dict[str, Any]) -> None:
        nonlocal completed_tracks, started_work
        if shared() and int(status.get('downloaded_bytes') or 0) > MAX_FILE_BYTES:
            raise RuntimeError('单个下载轨道超过 1 GiB 上限。')
        state = status.get("status")
        if state == "downloading" and status.get("downloaded_bytes"):
            info = status.get("info_dict") or {}
            if not started_work and info.get("url") and info["url"] != source and not info.get("is_live") and info.get("id"):
                started_work = work_identity(info)
        if progress_callback is None:
            return
        if state == "downloading":
            downloaded = int(status.get("downloaded_bytes") or 0)
            total = int(status.get("total_bytes") or status.get("total_bytes_estimate") or 0)
            ratio = min(downloaded / total, 1.0) if total else 0.0
            if merge_audio:
                if completed_tracks == 0:
                    percent = ratio * 70
                    phase = "正在下载视频轨"
                else:
                    percent = 70 + ratio * 20
                    phase = "正在下载音频轨"
            else:
                percent = ratio * 95
                phase = "正在下载视频"
            progress_callback(
                {
                    "status": "downloading",
                    "phase": phase,
                    "track": ("音频轨" if completed_tracks else "视频轨") if merge_audio else "视频",
                    "percent": round(percent, 1),
                    "downloaded_bytes": downloaded,
                    "total_bytes": total,
                    "speed": status.get("speed"),
                    "eta": status.get("eta"),
                }
            )
        elif state == "finished":
            completed_tracks += 1
            merging = merge_audio and completed_tracks >= 2
            progress_callback(
                {
                    "status": "merging" if merging else "downloading",
                    "phase": "正在合并音频与视频" if merging else "正在准备音频轨" if merge_audio else "正在整理文件",
                    "percent": 94 if merging else 70 if merge_audio else 96,
                    "speed": None,
                    "eta": None,
                }
            )

    def postprocessor_hook(status: dict[str, Any]) -> None:
        if progress_callback is None or not merge_audio:
            return
        if status.get("status") in {"started", "processing"}:
            progress_callback(
                {
                    "status": "merging",
                    "phase": "正在合并音频与视频",
                    "percent": 96,
                    "speed": None,
                    "eta": None,
                }
            )

    log = _MediaLog()
    options = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "nocolor": True,
        "format": selector,
        "logger": log,
        "match_filter": same_work,
        "post_hooks": [final_files.append],
        "noplaylist": True,
        "playlistend": 1,
        "skip_unavailable_fragments": False,
        "merge_output_format": "mp4",
        "socket_timeout": 30,
        "nocheckcertificate": not shared(),
        "windowsfilenames": True,
        "progress_hooks": [progress_hook],
        "postprocessor_hooks": [postprocessor_hook],
    }
    if shared():
        options.update(max_filesize=MAX_FILE_BYTES, cachedir=False, retries=1, extractor_retries=1, fragment_retries=1)
    if ffmpeg:
        options["ffmpeg_location"] = ffmpeg
    # A refreshed URL may identify different bytes. Never append to an old
    # partial file or mistake a completed video-only track for the final file.
    with _extractor_cookiefile(source) as cookiefile:
        if cookiefile:
            options["cookiefile"] = cookiefile
        for attempt in range(2):
            with tempfile.TemporaryDirectory(dir=directory) as scratch:
                root = Path(scratch)
                options["outtmpl"] = str(root / "%(title).120B [%(id)s].%(ext)s")
                final_files.clear()
                completed_tracks = 0
                try:
                    with yt_dlp.YoutubeDL(dict(options)) as ydl:
                        ydl.extract_info(source, download=True)
                except Exception as error:
                    if log.too_large:
                        raise RuntimeError('下载文件超出限制。') from None
                    message = _ANSI_ESCAPE.sub("", str(error))
                    if (attempt or not started_work or
                            not re.search(r"unable to download video data:\s*HTTP Error (403|410)\b", message, re.I) or
                            _download_problem(error)["error_code"] not in {"media_forbidden", "media_unavailable"}):
                        raise
                    if progress_callback:
                        progress_callback({"status": "downloading", "phase": "正在重新解析，将从头下载一次",
                                           "refreshed": True, "track": "", "percent": 0, "downloaded_bytes": 0,
                                           "total_bytes": 0, "speed": None, "eta": None})
                    continue
                if log.too_large:
                    raise RuntimeError('下载文件超出限制。')
                if len(final_files) == 1:
                    output = Path(final_files[0])
                    if (output.is_file() and not output.is_symlink() and output.resolve().parent == root.resolve()
                            and output.stat().st_size > 0):
                        return output.replace(directory / output.name)
                raise RuntimeError("未取得可用的下载文件，请检查文件大小和视频权限。")
    raise RuntimeError("未取得可用的下载文件。")


def _download_bilibili_dash_file(
    source: str,
    format_id: str,
    directory: Path,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> Path:
    ffmpeg = ffmpeg_path()
    detail = _bilibili_extract(source)
    selected = next((item for item in detail.get("formats") or [] if item.get("format_id") == format_id), None)
    if not selected and re.fullmatch(r"bili-dash-\d+", format_id):
        # Accept the earlier quality-only selector without changing resolution.
        selected = next((item for item in detail.get("formats") or []
                         if item.get("format_id", "").startswith(format_id + "-")), None)
    if not selected or not selected.get("url"):
        raise RuntimeError("所选哔哩哔哩清晰度已经失效，请重新解析")
    if selected.get("audio_url") and not ffmpeg:
        raise RuntimeError("哔哩哔哩无水印版本需要合并音频，请先安装 ffmpeg")
    headers = selected.get("http_headers") or {}

    def download_track(url: str, target: Path, phase: str, start_percent: float, span: float) -> None:
        request = urllib.request.Request(url, headers=headers)
        started = time.time()
        downloaded = 0
        with _open_track(request, timeout=60) as response, target.open("wb") as output:
            total = int(response.headers.get("Content-Length") or 0)
            if shared() and total > MAX_FILE_BYTES:
                raise RuntimeError('单个下载轨道超过 1 GiB 上限。')
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                if shared() and downloaded + len(chunk) > MAX_FILE_BYTES:
                    raise RuntimeError("单个下载轨道超过 1 GiB 上限。")
                output.write(chunk)
                downloaded += len(chunk)
                if progress_callback:
                    elapsed = max(time.time() - started, 0.001)
                    speed = downloaded / elapsed
                    ratio = min(downloaded / total, 1.0) if total else 0.0
                    progress_callback(
                        {
                            "status": "downloading",
                            "phase": phase,
                            "track": "音频轨" if start_percent == 70 else "视频轨",
                            "percent": round(start_percent + ratio * span, 1),
                            "downloaded_bytes": downloaded,
                            "total_bytes": total,
                            "speed": speed,
                            "eta": (total - downloaded) / speed if total and speed else None,
                        }
                    )

            if not downloaded or (total and downloaded != total):
                raise ConnectionError('媒体传输不完整')

    video_path = directory / "video.m4s"
    audio_path = directory / "audio.m4s"
    download_track(selected["url"], video_path, "正在下载无水印视频轨", 2, 68)
    safe_title = re.sub(r"[\\/:*?\"<>|]+", "-", detail.get("title") or "bilibili-video").strip(" .")[:120]
    output = directory / f"{safe_title or 'bilibili-video'}.mp4"
    if not selected.get("audio_url"):
        return video_path.replace(output)
    download_track(selected["audio_url"], audio_path, "正在下载音频轨", 70, 20)
    if progress_callback:
        progress_callback({"status": "merging", "phase": "正在合并音频与视频", "percent": 94, "speed": None, "eta": None})
    completed = subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-i", str(video_path), "-i", str(audio_path), "-c", "copy", "-movflags", "+faststart", str(output)],
        capture_output=True,
        text=True,
        timeout=300,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if BUNDLED else 0,
    )
    if completed.returncode != 0 or not output.exists():
        raise RuntimeError(f"ffmpeg 合并失败：{completed.stderr.strip()[-500:]}")
    video_path.unlink(missing_ok=True)
    audio_path.unlink(missing_ok=True)
    return output


def _download_selected_file(
    source: str,
    format_id: str,
    merge_audio: bool,
    directory: Path,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> Path:
    if _is_bilibili_source(source) and format_id.startswith("bili-dash-"):
        result = _download_bilibili_dash_file(source, format_id, directory, progress_callback)
    else:
        result = _download_ytdlp_file(source, format_id, merge_audio, directory, progress_callback)
    if shared():
        if result.stat().st_size > MAX_FILE_BYTES or result.resolve().parent != directory.resolve():
            raise RuntimeError('下载文件超出限制。')
        # This is a dedicated per-job directory. Keep only the final download.
        for path in directory.iterdir():
            if path != result and path.is_file():
                path.unlink(missing_ok=True)
    return result


def _build_format_file(source: str, format_id: str, merge_audio: bool) -> tuple[Path, Path]:
    directory = _temp_area("x-download-ytdlp-")
    try:
        return _download_selected_file(source, format_id, merge_audio, directory), directory
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise


async def _prepare_ytdlp_download(
    source: str,
    format_id: str,
    merge_audio: bool,
    title: str | None = None,
):
    try:
        output, directory = await _build_temporary_file(_build_format_file, source, format_id, merge_audio)
    except Exception as error:
        return JSONResponse(
            _download_problem(error),
            status_code=502,
        )
    media_type = mimetypes.guess_type(output.name)[0] or "application/octet-stream"
    return FileResponse(
        output,
        media_type=media_type,
        headers={"Content-Disposition": attachment_header(download_filename(title or output.stem, output.suffix))},
        background=BackgroundTask(shutil.rmtree, directory, ignore_errors=True),
    )


def _update_download_job(job_id: str, **changes: Any) -> None:
    with _download_jobs_lock:
        job = _download_jobs.get(job_id)
        if not job:
            return
        job.update(changes)
        job["updated_at"] = time.time()


def _public_download_job(job_id: str, owner: int = 0) -> dict[str, Any] | None:
    with _download_jobs_lock:
        job = _download_jobs.get(job_id)
        if not job or job.get("owner", 0) != owner:
            return None
        return {
            "job_id": job_id,
            "status": job.get("status"),
            "phase": job.get("phase"),
            "percent": job.get("percent", 0),
            "downloaded_bytes": job.get("downloaded_bytes", 0),
            "total_bytes": job.get("total_bytes", 0),
            "speed": job.get("speed"),
            "eta": job.get("eta"),
            "filename": job.get("filename") or "",
            "error": job.get("error") or "",
            "error_code": job.get("error_code") or "",
            "refreshed": bool(job.get("refreshed")),
            "track": job.get("track") or "",
            "download_url": f"/api/download-jobs/{job_id}/file"
            if job.get("status") == "ready"
            else "",
        }


def _remove_download_job(job_id: str) -> None:
    with _download_jobs_lock:
        job = _download_jobs.pop(job_id, None)
    if job and job.get("directory"):
        shutil.rmtree(job["directory"], ignore_errors=True)


def _cleanup_download_jobs() -> None:
    now = time.time()
    cutoff = now - _DOWNLOAD_JOB_TTL
    error_cutoff = now - 5 * 60
    with _download_jobs_lock:
        expired = [
            job_id
            for job_id, job in _download_jobs.items()
            if job.get("status") in {"ready", "error"}
            and job.get("updated_at", 0) < (error_cutoff if job.get("owner") and job["status"] == "error" else cutoff)
        ]
    for job_id in expired:
        _remove_download_job(job_id)


def _run_download_job(job_id: str) -> None:
    with _download_jobs_lock:
        job = _download_jobs.get(job_id)
        if not job:
            return
        source = job["source"]
        format_id = job["format_id"]
        merge_audio = job["merge_audio"]
        title = job.get("title")
        directory = Path(job["directory"])
        charge = job.get("charge")
        media_url = job.get("media_url")
        detail = job.get("detail")
    _update_download_job(
        job_id,
        status="downloading",
        phase="正在连接媒体服务器",
        percent=1,
    )
    try:
        def report(progress):
            _update_download_job(job_id, **progress)

        output = (_download_direct_file(source, media_url, format_id, directory, detail, report) if media_url else
                  _download_selected_file(source, format_id, merge_audio, directory, report))
        size = output.stat().st_size
        if charge:
            charge.finish('ready')
        _update_download_job(
            job_id,
            status="ready",
            phase="处理完成，请确认保存位置",
            track="",
            percent=100,
            downloaded_bytes=size,
            total_bytes=size,
            speed=None,
            eta=0,
            output=str(output),
            filename=download_filename(title or output.stem, output.suffix),
        )
    except Exception as error:
        if charge:
            charge.finish('failed')
        shutil.rmtree(directory, ignore_errors=True)
        _update_download_job(
            job_id,
            status="error",
            **_download_problem(error),
            speed=None,
            eta=None,
        )


@router.post("/api/download-jobs", openapi_extra=DOWNLOAD_BODY, status_code=202)
async def create_download_job(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)
    if not isinstance(body, dict) or not isinstance(body.get("url"), str):
        return JSONResponse({"success": False, "error": "请输入作品链接"}, status_code=400)
    source = _submitted_source(body["url"])
    format_id = str(body.get("format_id") or "").strip()
    media_url = body.get("media_url", "")
    if not isinstance(media_url, str) or (media_url and (not media_url.startswith(("http://", "https://")) or len(media_url) > 16384)):
        return JSONResponse({"error": "invalid media_url"}, status_code=400)
    merge_audio = bool(body.get("merge_audio", True))
    title = body.get("title")
    title = title[:1024] if isinstance(title, str) else None
    if not source.startswith(("http://", "https://")):
        return JSONResponse({"error": "unsupported url"}, status_code=400)
    if (not media_url and not format_id) or (format_id and not re.fullmatch(r"[0-9A-Za-z_.-]+", format_id)):
        return JSONResponse({"error": "invalid format_id"}, status_code=400)

    owner = member(request)
    if format_id.startswith('ytweb-') or (channels_share_id(source) and not media_url):
        return JSONResponse({'error_code': 'grant_expired', 'error': '请重新解析作品后再下载。'}, status_code=403)
    if denied := require_grant(request, 'media' if media_url else 'format:' + format_id, media_url or source):
        return denied
    if owner and media_url and request.app.state.grants.source(owner, 'media', media_url) != source:
        return JSONResponse({'error_code': 'grant_expired', 'error': '请重新解析作品后再下载。'}, status_code=403)
    _cleanup_download_jobs()
    with _download_jobs_lock:
        active_jobs = sum(
            job.get("status") in {"queued", "downloading", "merging"}
            for job in _download_jobs.values()
        )
        if active_jobs >= (2 if shared() else 4):
            return JSONResponse(
                {"error": "当前下载任务较多，请等待已有任务完成后重试"},
                status_code=429,
            )
        if owner and any(j.get("owner") == owner and j.get("status") in {"queued", "downloading", "merging"}
                         for j in _download_jobs.values()):
            return JSONResponse({"error": "每个账号可同时处理 1 个合并任务。"}, status_code=429)
        if owner and (sum(1 for j in _download_jobs.values() if j.get('owner') == owner and j['status']=='ready') >= 2
                      or sum(1 for j in _download_jobs.values() if j['status']=='ready') >= 8):
            return JSONResponse({'error':'待取回的合并文件较多，请先下载已有文件或等待清理。'}, status_code=429)
        job_id = uuid.uuid4().hex
        parent = request.app.state.job_dir / str(owner) if owner else None
        try:
            if parent:
                parent.mkdir(mode=0o700, exist_ok=True)
            directory = Path(tempfile.mkdtemp(prefix="x-download-job-", dir=parent))
        except OSError as error:
            return JSONResponse(_download_problem(error), status_code=507 if error.errno == errno.ENOSPC else 503)
        try:
            charge = charge_download(request, source, title)
        except BaseException:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        if isinstance(charge, JSONResponse):
            shutil.rmtree(directory, ignore_errors=True)
            return charge
        now = time.time()
        _download_jobs[job_id] = {
            "owner": owner,
            "source": source,
            "format_id": format_id,
            "media_url": media_url,
            "detail": _cached_download_detail(owner, source) if media_url else None,
            "merge_audio": merge_audio,
            "title": title,
            "charge": charge,
            "directory": str(directory),
            "status": "queued",
            "phase": "正在排队",
            "percent": 0,
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "speed": None,
            "eta": None,
            "created_at": now,
            "updated_at": now,
        }
    try:
        _download_executor.submit(_run_download_job, job_id)
    except RuntimeError:
        charge.finish('refunded')
        _remove_download_job(job_id)
        return JSONResponse({"error": "下载服务暂时不可用，请稍后重试"}, status_code=503)
    return JSONResponse(_public_download_job(job_id, member(request)), status_code=202)


@router.get("/api/download-jobs/{job_id}")
async def get_download_job(job_id: str, request: Request):
    _cleanup_download_jobs()
    job = _public_download_job(job_id, member(request))
    if not job:
        return JSONResponse({"error": "download job not found"}, status_code=404)
    return JSONResponse(job)


@router.get("/api/download-jobs/{job_id}/file")
async def get_download_job_file(job_id: str, request: Request):
    with _download_jobs_lock:
        job = _download_jobs.get(job_id)
        if job and job.get("owner", 0) != member(request):
            job = None
        status = job.get("status") if job else None
        output = Path(job["output"]) if job and job.get("output") else None
        filename = job.get("filename") if job else None
    if not job:
        return JSONResponse({"error": "download job not found"}, status_code=404)
    if status != "ready" or not output or not output.is_file():
        return JSONResponse({"error": "download is not ready"}, status_code=409)
    media_type = mimetypes.guess_type(output.name)[0] or "application/octet-stream"
    return FileResponse(
        output,
        media_type=media_type,
        headers={"Content-Disposition": attachment_header(filename or output.name)},
        background=None if "range" in request.headers else BackgroundTask(_remove_download_job, job_id),
    )
