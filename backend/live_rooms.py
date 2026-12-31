"""Public live-room links and room status, independent of the video parser."""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit


@dataclass(frozen=True)
class Variant:
    quality: str
    protocol: str
    url: str
    line: str = ""
    rank: int = 0
    width: int = 0
    height: int = 0
    fps: float = 0
    bitrate: int = 0


class PublicMediaPage(HTMLParser):
    """Read links deliberately exposed by an HTML player, without executing its scripts."""

    def __init__(self, url: str):
        super().__init__()
        self.url = url
        self.title = ""
        self._in_title = False
        self._video = False
        self.variants: list[Variant] = []

    def handle_starttag(self, tag: str, attrs: list):
        attrs = {k: v for k, v in attrs if v}
        if tag == "title":
            self._in_title = True
        elif tag in {"video", "audio"}:
            self._video = True
        if tag == "meta":
            name = (attrs.get("property") or attrs.get("name") or "").lower()
            if name == "og:title" and attrs.get("content"):
                self.title = attrs["content"][:256]
            if name not in {"og:video", "og:video:url", "og:video:secure_url", "twitter:player:stream"}:
                return
            src = attrs.get("content")
        elif tag in {"video", "audio"} or (self._video and tag == "source"):
            src = attrs.get("src")
        else:
            return
        if not src or len(self.variants) >= 6:
            return
        target = urljoin(self.url, src.strip())
        parsed = urlsplit(target)
        if parsed.scheme not in {"http", "https"} or any(v.url == target for v in self.variants):
            return
        path = parsed.path.lower()
        mime = attrs.get("type", "").lower()
        if path.endswith(".m3u8") or "mpegurl" in mime:
            protocol = "hls"
        elif path.endswith(".flv") or mime == "video/x-flv":
            protocol = "flv"
        else:
            return
        self.variants.append(Variant(attrs.get("label", "默认画质")[:40], protocol, target))

    def handle_endtag(self, tag: str):
        if tag == "title":
            self._in_title = False
        elif tag in {"video", "audio"}:
            self._video = False

    def handle_data(self, data: str):
        if self._in_title and not self.title:
            self.title = data.strip()[:256]


class RoomUnavailable(RuntimeError):
    """A platform has explicitly reported an unavailable room."""

    def __init__(self, message: str, code: str = "offline"):
        super().__init__(message)
        self.code = code


def share_url(value: Any) -> str:
    """Take just the URL from a mobile share, preserving signed stream queries."""
    if not isinstance(value, str) or len(value) > 16384:
        raise ValueError("请粘贴一条直播间链接或分享文案")
    links = re.findall(r"https?://[^\s<>\"“”【】《》，。！？；]+", value, re.I)
    if len(links) != 1:
        raise ValueError("请一次粘贴一条 HTTP(S) 直播链接或分享文案")
    url = links[0].rstrip("）】》")
    if value.strip() != url:
        url = url.rstrip(".,;!)']")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise ValueError("直播链接格式不正确") from None
    if port or parsed.username is not None or parsed.password is not None:
        return url
    host = parsed.hostname
    path = parsed.path.rstrip("/")
    if host in {"live.bilibili.com", "m.live.bilibili.com"}:
        match = re.fullmatch(r"/(?:blanc/|h5/)?(\d+)", path)
        if match:
            return "https://live.bilibili.com/" + match[1]
    if host in {"m.huya.com", "m.douyu.com", "m.twitch.tv"} and re.fullmatch(r"/[\w-]+", path):
        return "https://www." + host[2:] + path
    if ref := douyin_ref(url):
        kind, identifier = ref
        if kind == "room_id":
            return "https://webcast.amemv.com/douyin/webcast/reflow/" + identifier
        return "https://live.douyin.com/" + identifier
    if host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
        if re.fullmatch(r"/(?:@[^/]+|(?:channel|user|c)/[^/]+)/live", path):
            return "https://www.youtube.com" + path
        if match := re.fullmatch(r"/live/([\w-]{11})", path):
            return "https://www.youtube.com/watch?v=" + match[1]
    if host in {"tiktok.com", "www.tiktok.com", "m.tiktok.com"} and re.fullmatch(r"/@[\w.-]+/live", path):
        return "https://www.tiktok.com" + path
    if host in {"kick.com", "www.kick.com"} and re.fullmatch(r"/[\w-]+", path) and "clip=" not in parsed.query:
        return "https://kick.com" + path
    return url


def _object(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _items(value: Any):
    return (x for x in value if isinstance(x, dict)) if isinstance(value, list) else ()


def _page_json(text: str, marker: str) -> dict:
    _, found, tail = text.partition(marker)
    if not found:
        return {}
    try:
        return _object(json.JSONDecoder().raw_decode(tail.lstrip())[0])
    except (ValueError, RecursionError):
        return {}


def bili_room(text: str) -> dict:
    data = _page_json(text, "window.__NEPTUNE_IS_MY_WAIFU__=")
    init = _object(_object(data.get("roomInitRes")).get("data"))
    info = _object(_object(data.get("roomInfoRes")).get("data"))
    room = _object(info.get("room_info"))
    author = _object(_object(info.get("anchor_info")).get("base_info"))
    status = init.get("live_status", room.get("live_status"))
    if status == 2:
        raise RoomUnavailable("这个哔哩哔哩直播间正在轮播，主播尚未开播。", "replay")
    if status == 0:
        raise RoomUnavailable("这个哔哩哔哩直播间目前未开播，请开播后重试。")
    if status != 1:
        return {}
    if (init.get("encrypted") and not init.get("pwd_verified")) or init.get("is_locked"):
        raise RoomUnavailable("该哔哩哔哩直播间限制了公开观看。", "restricted")
    play = _object(_object(init.get("playurl_info")).get("playurl"))
    names = {q.get("qn"): q.get("desc") for q in _items(play.get("g_qn_desc")) if "/" not in str(q.get("desc"))}
    variants = []
    for stream in _items(play.get("stream")):
        for fmt in _items(stream.get("format")):
            container = fmt.get("format_name")
            if container not in {"flv", "ts", "fmp4"}:
                continue
            for codec in _items(fmt.get("codec")):
                base = codec.get("base_url")
                if not isinstance(base, str) or not base.startswith("/"):
                    continue
                qn = codec.get("current_qn")
                name = names.get(qn) or (f"画质 {qn}" if qn else "默认画质")
                encoding = {"avc": "H.264", "hevc": "H.265"}.get(codec.get("codec_name"), "")
                for entry in _items(codec.get("url_info")):
                    host = entry.get("host")
                    if isinstance(host, str) and host.startswith(("https://", "http://")):
                        target = host.rstrip("/") + base + (entry.get("extra") or "")
                        line = (encoding + (" fMP4" if container == "fmp4" else "")).strip()
                        variants.append(Variant(name, "flv" if container == "flv" else "hls", target, line, qn or 0))
    return {"title": room.get("title"), "uploader": author.get("uname"), "thumbnail": room.get("cover"),
            "variants": variants}


# Adapted from hiyufan/shizhen's douyin_live (MIT, see materials/LICENSE).
_RID = r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,79}"


def douyin_ref(url: str) -> tuple[str, str] | None:
    """Do not confuse a search result's open post or a signed CDN URL with a room."""
    p = urlsplit(url)
    if p.scheme not in ('http', 'https') or p.username is not None or p.port is not None:
        return None
    host, path = p.hostname, p.path.rstrip('/')
    if host == 'live.douyin.com':
        if re.fullmatch('/' + _RID, path) and not path.lower().endswith(('.flv', '.m3u8', '.mp4')):
            return 'web_rid', path[1:]
    if host not in ('douyin.com', 'www.douyin.com', 'www.iesdouyin.com', 'webcast.amemv.com'):
        return None
    if match := re.fullmatch(r'/(?:douyin/)?(?:webcast/reflow|share/live)/([0-9]{1,32})', path):
        return 'room_id', match[1]
    if host != 'webcast.amemv.com' and (match := re.search(r'/live/(' + _RID + ')$', path)):
        return 'web_rid', match[1]
    if host in ('douyin.com', 'www.douyin.com') and path.startswith('/search/'):
        query = parse_qs(p.query, keep_blank_values=True)
        ids = query.get('live_web_rid', [])
        if not {'modal_id', 'aweme_id'}.intersection(query) and len(ids) == 1 and re.fullmatch(_RID, ids[0]):
            return 'web_rid', ids[0]
    return None


def _json_dict(value: Any) -> dict:
    if isinstance(value, str):
        try:
            return _object(json.loads(value))
        except (ValueError, RecursionError):
            return {}
    return _object(value)


def _metric(value, limit):
    try:
        number = float(value)
        return number if math.isfinite(number) and 0 < number <= limit else 0
    except (TypeError, ValueError, OverflowError):
        return 0


def douyin_streams(room: dict, owner: dict, web_stream: dict | None = None) -> dict:
    if str(room.get('status')) == '4':
        raise RoomUnavailable('这场抖音直播已结束，请使用正在开播的直播间链接。')
    if str(room.get('status')) != '2':
        raise RoomUnavailable('这个抖音直播间目前未开播。')
    if room.get('is_private') or room.get('is_locked'):
        raise RoomUnavailable('该直播间暂不支持公开观看。', 'restricted')
    owner = _object(room.get('owner')) or owner
    stream = _object(room.get('stream_url')) or web_stream or {}
    pull = _object(_object(stream.get('live_core_sdk_data')).get('pull_data'))
    listed = {str(q.get('sdk_key')): q for q in _items(_object(pull.get('options')).get('qualities'))}
    variants, seen = [], set()

    def add(label, proto, target, *fields):
        if not isinstance(target, str) or target in seen or len(target) > 16384:
            return
        try:
            p = urlsplit(target)
            if (p.scheme not in ('http', 'https') or not p.hostname or p.username is not None or
                    p.port not in (None, 80, 443) or re.search(r'[\s\x00-\x1f\\]', target)):
                return
        except ValueError:
            return
        seen.add(target)
        variants.append(Variant(str(label)[:48], proto, target, *fields))

    for key, group in _object(_json_dict(pull.get('stream_data')).get('data')).items():
        main = _object(_object(group).get('main'))
        params, quality = _json_dict(main.get('sdk_params')), listed.get(key, {})
        resolution = str(params.get('resolution') or quality.get('resolution') or '')
        w, h = map(int, resolution.split('x')) if re.fullmatch(r'[0-9]{1,5}x[0-9]{1,5}', resolution) else (0, 0)
        codec = {'h264':'H.264', 'avc':'H.264', 'hevc':'H.265', 'h265':'H.265', 'bytevc1':'H.265',
                 'av1':'AV1'}.get(str(params.get('VCodec') or '').lower(), '')
        label = quality.get('name') or (f'{min(w,h)}p' if min(w,h) else key.lower())
        rank = int(_metric(quality.get('level'), 1000) * 1_000_000_000 + w * h)
        if key == 'ao':
            label, rank = '仅音频', -1
        for protocol in ('hls', 'flv'):
            add(label, protocol, main.get(protocol), codec, rank, w, h,
                _metric(params.get('fps'), 500), int(_metric(params.get('vbitrate'), 1_000_000_000)))
    for protocol, key in (('hls', 'hls_pull_url_map'), ('flv', 'flv_pull_url')):
        # The SDK may expose only some qualities. Keep additional published URLs in the legacy maps.
        for quality, link in _object(stream.get(key)).items():
            add(quality.lower(), protocol, link)
    if not any(v.protocol == 'hls' and v.rank >= 0 for v in variants):
        add('默认画质', 'hls', stream.get('hls_pull_url'))
    cover = _object(room.get('cover')).get('url_list')
    return {'title': room.get('title'), 'uploader': owner.get('nickname'), 'variants': variants,
            'thumbnail': cover[0] if isinstance(cover, list) and cover and isinstance(cover[0], str) else ''}


def douyin_room(text: str) -> dict:
    # Read embedded JSON data only; never execute page scripts.
    for script in text.split("self.__pace_f.push(")[1:]:
        if "roomStore" not in script or "roomInfo" not in script:
            continue
        try:
            record = json.JSONDecoder().raw_decode(script)[0]
            if not isinstance(record, list) or len(record) < 2 or not isinstance(record[1], str):
                continue
            data = json.loads(record[1].partition(":")[2])
        except (ValueError, RecursionError):
            continue
        for item in data if isinstance(data, list) else []:
            state = _object(_object(item).get("state"))
            info = _object(_object(state.get("roomStore")).get("roomInfo"))
            room = _object(info.get("room"))
            if str(room.get("status")) in {"2", "4"}:
                return douyin_streams(room, _object(info.get("anchor")), _object(info.get("web_stream_url")))
    return {}


def kuaishou_room(text: str) -> dict:
    # Kuaishou serializes some absent values as JS undefined instead of null.
    text = re.sub(r'("(?:[^"\\]|\\.)*")|(:\s*)undefined(?=\s*[,}])',
                  lambda m: m[1] or m[2] + "null", text)
    data = _page_json(text, "window.__INITIAL_STATE__=")
    playlist = _object(data.get("liveroom")).get("playList")
    if not isinstance(playlist, list) or not playlist:
        return {}
    current = _object(playlist[0])
    error = _object(current.get("errorType"))
    if error.get("title"):
        if "请求过快" in str(error["title"]):
            raise RoomUnavailable("快手暂时限制了访问频率，请稍后再试。", "busy")
        raise RoomUnavailable("快手暂未提供此直播间的公开画面，请在原页面确认直播状态。", "restricted")
    if current.get("isLiving") is False:
        raise RoomUnavailable("这个快手直播间目前未开播。")
    live = _object(current.get("liveStream"))
    if live.get("privateLive"):
        raise RoomUnavailable("这场快手直播暂不支持公开观看。", "restricted")
    author = _object(current.get("author")) or _object(live.get("author"))
    variants = []
    play = live.get("playUrls")
    groups = [("", item) for item in _items(play)]
    if isinstance(play, dict):
        groups = [("", play)] if "adaptationSet" in play else list(play.items())
    for codec, entry in groups:
        group = _object(_object(entry).get("adaptationSet"))
        for item in _items(group.get("representation")):
            link = item.get("url")
            if not isinstance(link, str) or item.get("hidden"):
                continue
            path = urlsplit(link).path.lower()
            protocol = "hls" if path.endswith(".m3u8") else "flv" if path.endswith(".flv") else ""
            if protocol:
                name = item.get("name") or item.get("shortName") or "默认画质"
                line = {"h264": "H.264", "hevc": "H.265"}.get(codec, "")
                variants.append(Variant(name, protocol, link, line, item.get("bitrate") or 0))
    if live.get("hlsPlayUrl") and not variants:
        variants.append(Variant("自动", "hls", live["hlsPlayUrl"]))
    return {"title": live.get("caption"), "uploader": author.get("name"),
            "thumbnail": live.get("poster"), "variants": variants}


def page_parser(url: str):
    parsed = urlsplit(url)
    path = parsed.path.rstrip("/")
    if parsed.hostname == "live.bilibili.com" and path[1:].isdigit():
        return bili_room
    if douyin_ref(url):
        return douyin_room
    if parsed.hostname == "live.kuaishou.com" and path.startswith("/u/"):
        return kuaishou_room
    return None


_LABELS = {"source": "原画", "full_hd1": "原画", "hd1": "超清", "sd2": "高清", "sd1": "标清",
           "origin": "原画", "auto": "自动", "ao": "仅音频", "hd": "高清", "uhd": "超清", "sd": "标清", "ld": "流畅",
           "audio_only": "仅音频", "audio": "仅音频", "best": "推荐", "worst": "流畅"}
_PRIORITY = {"原画": 100000, "推荐": 90000, "超清": 3000, "高清": 1500, "标清": 800, "流畅": 100, "仅音频": -1}


def prepare_formats(detail: dict, can_record: bool) -> None:
    """Keep the engine's stream names, but group equivalent playback lines for the UI."""
    formats = detail.get("formats", [])
    best_url = next((f.get("url") for f in formats if f.get("stream_name") == "best"), None)
    for i, item in enumerate(formats):
        if not item.get("format_id"):
            continue
        url = item.get("url") or ""
        protocol = str(item.get("protocol") or "").lower()
        path = urlsplit(url).path.lower()
        if "m3u8" in protocol or path.endswith(".m3u8"):
            protocol = "hls"
        elif path.endswith(".flv") or item.get("ext") == "flv":
            protocol = "flv"
        item["protocol"] = protocol
        name = item.get("stream_name") or f"{item['engine']}-{i}"
        item["stream_name"] = name
        raw = str(item.get("quality") or name)
        line = item.get("line", "")
        if detail.get("platform") == "虎牙" and (match := re.fullmatch(r"([a-z0-9]+)_(source|\d+k)", raw)):
            line, raw = match[1].upper(), match[2]
        elif detail.get("platform") == "TikTok" and (match := re.fullmatch(r"h(26[45])_(.+)", raw)):
            line, raw = "H." + match[1], match[2]
            item["protocol"] = protocol = "flv"
        elif match := re.fullmatch(r"(.+)_alt(\d*)", raw):
            line, raw = "备用" + match[2], match[1]
        label = _LABELS.get(raw, raw)
        score = _PRIORITY.get(label, 0)
        if re.fullmatch(r"\d+k", raw):
            score = int(raw[:-1])
            label = f"{score / 1000:g} Mbps"
        elif re.match(r"^\d+p", raw):
            score = int(raw.split("p")[0])
        if raw in {"hd_60", "uhd_60"}:
            label = _LABELS[raw[:-3]] + " · 60 FPS"
            score = _PRIORITY[_LABELS[raw[:-3]]] + 1
        if item.get("vcodec") == "none":
            label = "仅音频 · " + label
            score = -1
        elif item.get("acodec") == "none":
            label += " · 无声"
        item["display_label"] = label
        item["line"] = line
        item["recommended"] = bool(url and url == best_url)
        item["rank"] = item.get("rank") or score or item.get("height") or item.get("tbr") or 0
        item["recordable"] = can_record and detail.get("is_live") is not False and (
            item.get("engine") == "streamlink" or (bool(url) and protocol in {"hls", "flv"})
        )
