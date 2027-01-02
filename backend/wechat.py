"""Resolve public WeChat Channels shares without forwarding account credentials."""
from __future__ import annotations

import asyncio
import json
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.responses import JSONResponse

from backend.sharing import MAX_FILE_BYTES, MAX_METADATA_BYTES, shared

_ORIGIN = "https://channels.weixin.qq.com"
_PREVIEW = _ORIGIN + "/finder-preview/pages/sph?id="
_MEDIA_HEADERS = {"Referer": _ORIGIN + "/"}
_PROBE_BYTES = 32 * 1024
_MAX_MOVIE_METADATA = 512 * 1024


def channels_share_id(url: str) -> str:
    if (not isinstance(url, str) or len(url) > 8192 or
            any(c.isspace() or ord(c) < 32 or c == "\\" for c in url)):
        return ""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() != parsed.hostname:
        return ""
    path = parsed.path.rstrip("/")
    if parsed.hostname in {"weixin.qq.com", "mp.weixin.qq.com"} and path.startswith("/sph/"):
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
    "no_video": "微信仅返回作品信息，没有提供可播放的视频地址。本站无法预览或下载这条视频。",
    "media": "微信返回了视频地址，但文件检查未通过。地址可能已过期或当前网络无法访问。",
    "failed": "未能完成视频号解析，请重新复制公开分享链接。",
}


def channels_preview_response(url: str, *, live: bool = False, detail: dict | None = None) -> JSONResponse | None:
    share_id = channels_share_id(url)
    if not share_id:
        return None
    code = "live" if live else (detail or {}).get("wechat_error", "failed")
    reason = _FAILURES.get(code, _FAILURES["failed"])
    if code == "no_video" and detail and detail.get("thumbnail"):
        reason = "微信只返回了封面和作品信息，没有提供视频地址。本站无法预览或下载这条视频。"
    if code in {"official_network", "media"} and shared():
        reason += "管理员可运行 x diagnose 检查网络。"
    return JSONResponse(
        {"success": False, "error": reason, "error_code": "wechat_" + code,
         "preview_url": _PREVIEW + share_id, "data": detail},
        status_code=422,
    )


def _cdn_url(value: Any, *, image: bool = False) -> str:
    if (not isinstance(value, str) or not 0 < len(value) <= 8192 or not value.isascii()
            or any(c.isspace() or ord(c) == 127 or ord(c) < 32 or c == "\\" for c in value)):
        return ""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    host = parsed.hostname or ""
    valid = host == "finder.video.qq.com" or host.endswith(".finder.video.qq.com")
    if image:
        valid = valid or host.endswith((".qlogo.cn", ".qpic.cn"))
    if (not valid or parsed.netloc.lower() != host or parsed.scheme not in {"https", "http"}
            or not re.fullmatch(r"(?:[a-z0-9-]{1,63}\.)+[a-z]+", host)):
        return ""
    return parsed._replace(scheme="https", fragment="").geturl()


class _PageVideo(HTMLParser):
    """Read explicit media markup only. Never follow embeds or parse arbitrary script URLs."""
    def __init__(self, share_id: str):
        super().__init__()
        self.share_id = share_id
        self.mismatch = False
        self.meta: list[str] = []
        self.players: list[list[str]] = []
        self.in_video = False

    def handle_starttag(self, tag, attrs):
        if tag not in {"meta", "video", "source"}:
            return
        values = dict(attrs)
        if tag == "meta":
            key = (values.get("property") or values.get("name") or "").lower()
            content = values.get("content") or ""
            if key == "og:url" and content and channels_share_id(content) != self.share_id:
                self.mismatch = True
            if key in {"og:video", "og:video:url", "og:video:secure_url", "twitter:player:stream"}:
                if len(self.meta) < 4 and (url := _cdn_url(content)) and url not in self.meta:
                    self.meta.append(url)
            return
        if tag == "video":
            self.in_video = True
            if len(self.players) < 2:
                self.players.append([])
        if self.in_video and len(self.players) == 1 and len(self.players[0]) < 4:
            if (url := _cdn_url(values.get("src"))) and url not in self.players[0]:
                self.players[0].append(url)

    def handle_endtag(self, tag):
        if tag == "video":
            self.in_video = False

    def sources(self) -> list[str]:
        if self.mismatch:
            return []
        # An unlabelled page with multiple players may contain unrelated works.
        return self.meta or (self.players[0] if len(self.players) == 1 else [])


async def _read_bytes(response, limit: int) -> bytearray:
    response.raise_for_status()
    content = bytearray()
    async for chunk in response.aiter_bytes(64 * 1024):
        if len(content) + len(chunk) > limit:
            raise ValueError("作品信息过大，请尝试其他链接。")
        content.extend(chunk)
    return content


async def _feed_json(client, method, url, **kwargs):
    async with client.stream(method, url, **kwargs) as response:
        return json.loads(await _read_bytes(response, MAX_METADATA_BYTES))


async def _official_feed(share_id: str) -> dict:
    preview = _PREVIEW + share_id
    async with httpx.AsyncClient(timeout=6, trust_env=not shared(), follow_redirects=False) as client:
        # Check the feed before probing any page media. Keep its cookies off the CDN.
        markup = _PageVideo(share_id)
        async with client.stream("GET", preview) as page:
            page.raise_for_status()
            try:
                html = await _read_bytes(page, 512 * 1024)
                markup.feed(html.decode("utf-8", "replace"))
                markup.close()
            except (ValueError, AssertionError):
                # A very large or malformed page does not invalidate the official feed.
                markup = _PageVideo(share_id)
        payload = await _feed_json(
            client, "POST", _ORIGIN + "/finder-preview/api/feed/get_feed_info",
            json={"baseReq": {"generalToken": ""}, "shortUri": share_id},
            headers={"Origin": _ORIGIN, "Referer": preview},
        )
        result = _obj(payload)
        if result.get("errCode") not in (None, 0, "0"):
            raise ValueError("微信预览请求失败")
        return {**_obj(result.get("data")), "_page_videos": markup.sources()}


def _boxes(prefix: bytes | bytearray, start: int, limit: int):
    """Walk MP4 box headers, including a final box that extends beyond our sample."""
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


def _movie_duration(prefix: bytes | bytearray) -> float | None:
    """Read moov/mvhd in the existing probe. A large moov can extend past the prefix."""
    for kind, begin, end in _boxes(prefix, 0, len(prefix)):
        if kind != b"moov":
            continue
        limit = min(end, len(prefix))
        for name, pos, stop in _boxes(prefix, begin, limit):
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


def _track_size(track: bytes | bytearray) -> dict[str, int]:
    """Read the fixed-point display size from a direct child of this MP4 track."""
    for kind, pos, end in _boxes(track, 0, len(track)):
        if kind != b"tkhd" or end > len(track) or pos == end:
            continue
        if end - pos != {0: 84, 1: 96}.get(track[pos]):
            continue
        width = int.from_bytes(track[end - 8:end - 4], "big") >> 16
        height = int.from_bytes(track[end - 4:end], "big") >> 16
        if 0 < width <= 16384 and 0 < height <= 16384:
            return {"width": width, "height": height}
    return {}


def _probe_size(response: httpx.Response, start: int = 0, probe_length: int = _PROBE_BYTES) -> int | None:
    """Validate the returned range and file size before reading any media bytes."""
    headers = response.headers
    kind = headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if (kind not in {"video/mp4", "application/mp4", "application/octet-stream"}
            or headers.get("content-encoding", "identity").lower() != "identity"):
        return None
    length = headers.get("content-length")
    if response.status_code == 206:
        bounds = re.fullmatch(r"bytes (\d{1,15})-(\d{1,15})/(\d{1,15})", headers.get("content-range", ""), re.ASCII)
        if not bounds:
            return None
        begin, end, total = map(int, bounds.groups())
        if begin != start or begin > end or end + 1 != min(begin + probe_length, total):
            return None
        if length is not None and length != str(end - begin + 1):
            return None
        length = str(total)
    elif response.status_code != 200 or start:
        return None
    if not re.fullmatch(r"[0-9]{1,15}", length or "") or not 0 < int(length) <= MAX_FILE_BYTES:
        return None
    return int(length)


async def _media_sample(client, url: str, start: int = 0, expected: int | None = None, *,
                        length: int = _PROBE_BYTES):
    stop = min(start + length, expected or (start + length)) - 1
    headers = {**_MEDIA_HEADERS, "Range": f"bytes={start}-{stop}", "Accept-Encoding": "identity"}
    async with client.stream("GET", url, headers=headers) as response:
        total = _probe_size(response, start, length)
        if not total or (expected is not None and total != expected):
            raise ValueError("媒体范围或文件大小不匹配")
        sample = bytearray()
        async for chunk in response.aiter_bytes(8192):
            sample.extend(chunk[:length - len(sample)])
            if len(sample) >= length:
                break
        if len(sample) != min(total - start, length):
            raise ValueError("媒体数据不完整")
        return sample, total, response.status_code == 206


def _next_metadata_offset(prefix: bytes | bytearray, total: int) -> int | None:
    # In MP4 without fast-start, mdat precedes moov. The box header tells us
    # where the next metadata can start. Never search through the video payload.
    for kind, begin, end in _boxes(prefix, 0, len(prefix)):
        if end > total or kind == b"moov":
            return None
        if kind == b"mdat" and end + 8 <= total and total > len(prefix):
            return end
    return None


def _metadata_probe_length(sample: bytes | bytearray, total: int, offset: int) -> int | None:
    # Read only a declared, bounded moov box. Never scan arbitrary media bytes
    # or trust a length that extends beyond the file reported by the CDN.
    for kind, _, end in _boxes(sample, 0, len(sample)):
        if kind == b"moov":
            if len(sample) < end <= _MAX_MOVIE_METADATA and offset + end <= total:
                return end
            return None
    return None


def _video_track(sample: bytes | bytearray) -> tuple[dict, str]:
    """Read dimensions and codec from the same track, ignoring unrelated payload bytes."""
    def children(data, path):
        for kind, begin, end in _boxes(data, 0, len(data)):
            if kind == path[0]:
                child = data[begin:end]
                if len(path) == 1:
                    yield child
                else:
                    yield from children(child, path[1:])

    for track in children(sample, [b"moov", b"trak"]):
        dimensions = _track_size(track)
        if not dimensions:
            continue
        for stsd in children(track, [b"mdia", b"minf", b"stbl", b"stsd"]):
            if len(stsd) < 16 or not int.from_bytes(stsd[4:8], "big"):
                continue
            for entry, begin, end in _boxes(stsd, 8, len(stsd)):
                if end - begin < 78 or begin + 78 > len(stsd):
                    continue
                if entry in (b"avc1", b"avc3", b"hvc1", b"hev1"):
                    return dimensions, "h264" if entry.startswith(b"avc") else "h265"
    return {}, ""


async def _probe_format(client: httpx.AsyncClient, url: str) -> dict | None:
    """Probe up to three bounded samples, including larger MP4 movie metadata."""
    try:
        sample, total, ranges = await _media_sample(client, url)
        if sample[4:8] != b"ftyp":
            return None
        offset = (_next_metadata_offset(sample, total) if ranges else None) or 0
        if offset:
            sample, _, _ = await _media_sample(client, url, offset, total)
        if length := _metadata_probe_length(sample, total, offset):
            sample, _, _ = await _media_sample(client, url, offset, total, length=length)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError):
        return None
    duration = _movie_duration(sample)
    dimensions, codec = _video_track(sample)
    if not duration or not codec:
        return None
    label = "H.264" if codec == "h264" else "H.265"
    return {
        "url": url, "ext": "mp4", "format_id": "channels-" + codec,
        "vcodec": codec, "quality": label, **dimensions, "duration": duration,
        "filesize": total, "http_headers": _MEDIA_HEADERS,
    }


def _obj(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit or re.search(r"[\ud800-\udfff]", value):
        return ""
    return value.strip()


def _count(value: Any) -> str | int | None:
    if type(value) is int and 0 <= value <= 10**16:
        return value
    return _text(value, 64) or None


async def _verified_formats(candidates: list[Any]) -> list[dict]:
    urls = list(dict.fromkeys(url for value in candidates if (url := _cdn_url(value))))[:4]
    if not urls:
        return []
    async with httpx.AsyncClient(timeout=8, trust_env=not shared(), follow_redirects=False) as client:
        async def check(url):
            try:
                return await asyncio.wait_for(_probe_format(client, url), timeout=12)
            except asyncio.TimeoutError:
                return None
        checked = await asyncio.gather(*(check(url) for url in urls))
    # Preserve API ordering over page hints. Keep only variants of the same duration.
    variants = []
    ids = set()
    for item in checked:
        if not item:
            continue
        if variants and abs(item["duration"] - variants[0]["duration"]) > max(1, variants[0]["duration"] * 0.01):
            continue
        key = (item["vcodec"], item["width"], item["height"], item["filesize"])
        if key in ids:
            continue
        ids.add(key)
        if any(row["format_id"] == item["format_id"] for row in variants):
            item["format_id"] += "-" + str(len(variants) + 1)
        variants.append(item)
    return sorted(variants, key=lambda item: (-min(item["width"], item["height"]), item["vcodec"] != "h264"))


async def _read_official(share_id: str) -> tuple[dict, str]:
    try:
        official = _obj(await asyncio.wait_for(_official_feed(share_id), timeout=16))
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 429:
            return {}, "limited"
        if exc.response.status_code < 500:
            return {}, "restricted"
        return {}, "official_network"
    except (httpx.HTTPError, OSError, asyncio.TimeoutError):
        return {}, "official_network"
    except (ValueError, RecursionError):
        return {}, "official_reply"
    if (not isinstance(official.get("errMsg", {}), dict)
            or _obj(official.get("errMsg")).get("type") not in (None, 0, "0")):
        return {}, "restricted"
    if not isinstance(official.get("feedInfo"), dict):
        return {}, "official_reply"
    return official, ""


async def parse_channels(share_id: str) -> dict:
    short_url = "https://weixin.qq.com/sph/" + share_id
    official, failure = await _read_official(share_id)
    feed = _obj(official.get("feedInfo"))
    author = _obj(official.get("authorInfo"))
    candidates = [
        _obj(feed.get("h264VideoInfo")).get("videoUrl"),
        feed.get("videoUrl"),
        _obj(feed.get("h265VideoInfo")).get("videoUrl"),
    ]
    cover = _cdn_url(feed.get("coverUrl"), image=True)
    pictures = feed.get("picInfo")
    images = []
    if isinstance(pictures, list):
        for picture in pictures[:50]:
            image = _cdn_url(_obj(picture).get("url"), image=True)
            if image and image != cover and image not in images:
                images.append(image)
    if not images:
        candidates.extend(official.get("_page_videos", []))
    formats = await _verified_formats(candidates)
    if not formats and not images and not failure:
        failure = "media" if any(candidates) else "no_video"
    description = _text(feed.get("description"), 16384)
    nickname = _text(author.get("nickname"), 512)
    return {
        "platform": "wechat_channels", "source": short_url,
        "duration": formats[0].get("duration") if formats else None,
        "wechat_resolver": "official", "type": "image" if images and not formats else "video",
        "images": images,
        "title": description.splitlines()[0][:90] if description else "微信视频号作品",
        "desc": description, "thumbnail": cover or (images[0] if images else ""),
        "uploader": nickname,
        "avatar": _cdn_url(author.get("headImgUrl"), image=True),
        "digg_count": _count(feed.get("likeCountFmt")), "comment_count": _count(feed.get("commentCountFmt")),
        "share_count": _count(feed.get("forwardCountFmt")), "collect_count": _count(feed.get("favCountFmt")),
        "url": formats[0]["url"] if formats else (images[0] if images else ""),
        "formats": formats, "http_headers": _MEDIA_HEADERS,
        "preview_url": _PREVIEW + share_id,
        **({"wechat_error": failure} if failure else {}),
    }
