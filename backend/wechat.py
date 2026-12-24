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


def public_resolver_enabled() -> bool:
    return os.getenv("XDOWNLOAD_WECHAT_PUBLIC", "1").strip().lower() not in {"0", "false", "no", "off"}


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


def channels_preview_response(url: str, *, live: bool = False, detail: dict | None = None) -> JSONResponse | None:
    share_id = channels_share_id(url)
    if not share_id:
        return None
    reason = "未找到直播流，请切换到「作品解析」再试" if live else "暂未取得可用的视频，请稍后重新解析"
    return JSONResponse(
        {
            "success": False,
            "error": f"已识别微信视频号分享链接，{reason}。",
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
        return {} if result.get("errCode") else _obj(result.get("data"))


async def _public_feed(short_url: str) -> dict:
    # Only send the canonical public share URL. No tracking parameters, cookies or auth headers.
    async with httpx.AsyncClient(timeout=20) as client:
        result = await _feed_json(client, "GET", _PUBLIC_API, params={"url": short_url})
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, dict) or data.get("source") != "wechat-channels":
            return {}
        return data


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
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return None
    if b"hvc1" in prefix or b"hev1" in prefix:
        label = "H.265"
    elif b"avc1" in prefix or b"avc3" in prefix:
        label = "H.264"
    codec = {"H.264": "h264", "H.265": "h265"}.get(label, "mp4")
    return {
        "url": url, "ext": "mp4", "format_id": "channels-" + codec,
        "vcodec": codec, "quality": label if codec != "mp4" else "MP4",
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


async def parse_channels(share_id: str) -> dict:
    short_url = "https://weixin.qq.com/sph/" + share_id
    try:
        official = _obj(await _official_feed(share_id))
    except (httpx.HTTPError, ValueError):
        official = {}
    feed = _obj(official.get("feedInfo"))
    author = _obj(official.get("authorInfo"))
    formats = await _verified_formats([
        (_obj(feed.get("h264VideoInfo")).get("videoUrl"), "H.264"),
        (feed.get("videoUrl"), "MP4"),
        (_obj(feed.get("h265VideoInfo")).get("videoUrl"), "H.265"),
    ])
    extra = {}
    if not formats and public_resolver_enabled() and not _obj(official.get("errMsg")).get("type"):
        try:
            extra = await _public_feed(short_url)
        except (httpx.HTTPError, ValueError):
            pass
        provided = _obj(extra.get("author"))
        if author.get("nickname") and provided.get("name") and author["nickname"] != provided["name"]:
            extra = {}
        candidates = [(extra.get("video_url"), "MP4")]
        variants = extra.get("formats")
        if isinstance(variants, list):
            for item in variants[:4]:
                if isinstance(item, dict):
                    candidates.append((item.get("url"), str(item.get("codec") or item.get("label") or "MP4")))
        formats = await _verified_formats(candidates)
    description = str(feed.get("description") or extra.get("title") or "").strip()
    return {
        "platform": "wechat_channels", "source": short_url,
        "title": description.splitlines()[0][:90] if description else "微信视频号作品",
        "desc": description, "thumbnail": _cdn_url(feed.get("coverUrl") or extra.get("cover_url"), image=True),
        "uploader": str(author.get("nickname") or _obj(extra.get("author")).get("name") or ""),
        "avatar": _cdn_url(author.get("headImgUrl") or _obj(extra.get("author")).get("avatar"), image=True),
        "digg_count": feed.get("likeCountFmt"), "comment_count": feed.get("commentCountFmt"),
        "share_count": feed.get("forwardCountFmt"), "collect_count": feed.get("favCountFmt"),
        "url": formats[0]["url"] if formats else "", "formats": formats, "http_headers": _MEDIA_HEADERS,
        "preview_url": _PREVIEW + share_id,
    }
