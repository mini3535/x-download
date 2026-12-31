"""A single public note. Match its ID before reading any media, never inspect recommendations."""
import json
import re
from urllib.parse import urlsplit

from .base import BaseParser, VideoInfo, VideoAuthor, ImgInfo
from .errors import ParseError
from .quality import direct_format, apply_video_formats, number

_NOTE = re.compile(r'/(?:discovery/item|explore|search_result|user/profile/[\w-]+)/([a-fA-F0-9]{12,32})/?$')
_STATE = re.compile(r'window\.__INITIAL_STATE__\s*=\s*')
_UNDEFINED = re.compile(r'("(?:[^"\\]|\\.)*")|\bundefined\b')


def _state(text):
    match = _STATE.search(text)
    if not match:
        raise ParseError('restricted', '小红书未公开这篇笔记，请从作品分享菜单重新复制完整链接。')
    raw = text[match.end():].split('</script>', 1)[0]
    fixed = _UNDEFINED.sub(lambda m: m[1] or 'null', raw)
    return json.JSONDecoder().raw_decode(fixed)[0]


def _streams(value):
    return [track for rows in value.values() if isinstance(rows, list) for track in rows
            if isinstance(track, dict) and track.get('masterUrl')]


def _photo(item):
    # Only select URLs the note itself published. Prefer an explicitly provided original.
    candidates = [x for x in item.get('infoList') or [] if isinstance(x, dict) and x.get('url')]
    choice = next((x['url'] for x in candidates if x.get('imageScene') in ('WB_DFT', 'ORIGINAL')), '')
    url = item.get('urlOriginal') or choice or item.get('urlDefault') or item.get('url') or item.get('urlPre')
    if not url:
        return None
    live = _streams(item.get('stream') or {}) if item.get('livePhoto') else []
    clip = max(live, key=lambda x: number(x.get('height')) * number(x.get('width')), default={})
    return ImgInfo(url=url, live_photo_url=clip.get('masterUrl', ''))


class RedBook(BaseParser):
    async def parse_share_url(self, url):
        page = urlsplit(url)
        expected = _NOTE.fullmatch(page.path)
        if not expected and not (page.hostname in ('xhslink.com', 'www.xhslink.com') and
                                 re.fullmatch(r'/(?:[\w-]+/)?[\w-]+/?', page.path)):
            raise ParseError('unsupported', '请复制小红书单篇笔记的完整分享链接。')
        response = await self.fetch('GET', url, follow_redirects=True)
        match = expected or _NOTE.fullmatch(response.url.path)
        if not match:
            raise ParseError('restricted', '分享链接未指向可公开读取的小红书笔记。')
        ident = match[1]
        state = _state(response.text)
        desktop = state.get('note') or {}
        data = ((desktop.get('noteDetailMap') or {}).get(ident) or {}).get('note')
        data = data or ((state.get('noteData') or {}).get('data') or {}).get('noteData') or {}
        if not data or (data.get('noteId') or desktop.get('currentNoteId')) != ident:
            raise ParseError('restricted', '小红书未返回对应笔记，分享可能已过期或需要登录。')
        video = data.get('video') or {}
        stream = ((video.get('media') or {}).get('stream') or video.get('stream') or {})
        formats = [direct_format(x['masterUrl'], x) for x in _streams(stream)]
        photos = [photo for row in (data.get('imageList') or [])[:100] if (photo := _photo(row))]
        if data.get('type') == 'video' and not formats:
            raise ParseError('empty', '小红书只返回了封面，没有提供视频地址。')
        user = data.get('user') or {}
        info = VideoInfo('', photos[0].url if photos else '', title=data.get('title') or data.get('desc', '')[:80],
                         images=[] if video and formats else photos, author=VideoAuthor(name=user.get('nickname') or user.get('nickName') or ''),
                         duration=number((video.get('capa') or {}).get('duration')))
        return apply_video_formats(info, formats)
