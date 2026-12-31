"""Public notes and App share routing. Adapted from hiyufan/shizhen 2975710, see LICENSE."""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from backend.live_rooms import douyin_ref, share_url
from .base import BaseParser, ImgInfo, VideoAuthor, VideoInfo
from .catalog import note_id, permitted
from .errors import LiveShare, ParseError

_PUSH = re.compile(r'self\.__pace_f\.push\(\[1,\s*(?=")')
_ROUTER = re.compile(r'window\._ROUTER_DATA\s*=\s*')


async def expand(parser: BaseParser, url: str) -> str:
    """Resolve a mobile link to an identified first-party page, retaining no tracking query."""
    for _ in range(3):
        p = urlsplit(url)
        if p.hostname != 'v.douyin.com' or not re.fullmatch(r'/[a-zA-Z0-9_-]{2,120}/?', p.path):
            break
        url = await parser.redirect_target('https://v.douyin.com' + p.path)
        if not url:
            break
        if douyin_ref(url):
            raise LiveShare(share_url(url))
        if ident := note_id(url):
            return 'https://www.douyin.com/note/' + ident
        target = urlsplit(url)
        if target.hostname in ('douyin.com', 'www.douyin.com', 'www.iesdouyin.com', 'iesdouyin.com'):
            if match := re.fullmatch(r'/(?:share/)?video/([0-9]{1,24})/?', target.path):
                return 'https://www.douyin.com/video/' + match[1]
    raise ParseError('unsupported', '抖音短链没有跳转到公开作品或直播间，请重新复制分享链接。')


def _note(page: str, ident: str) -> dict:
    # Douyin can split one JSON record over several push calls. Read only data literals.
    decoder = json.JSONDecoder()
    chunks = []
    for match in _PUSH.finditer(page):
        try:
            value, pos = decoder.raw_decode(page, match.end())
        except ValueError:
            continue
        if page.startswith('])', pos) and isinstance(value, str):
            chunks.append(value)
    text = ''.join(chunks)
    # Walk the state records at most once. A matching ID is required even on pages with a single gallery.
    records = (m.end() for m in _ROUTER.finditer(page))
    def read(data, start):
        try:
            obj, _ = decoder.raw_decode(data, start)
        except ValueError:
            return None
        pending = [obj]
        for _ in range(50000):
            if not pending:
                return None
            row = pending.pop()
            if isinstance(row, dict):
                if str(row.get('awemeId') or row.get('aweme_id')) == ident and isinstance(row.get('images'), list):
                    return row
                pending.extend(row.values())
            elif isinstance(row, list):
                pending.extend(row)
        return None

    for start in records:
        if result := read(page, start):
            return result
    for line in text.splitlines():
        if ident not in line or 'images' not in line:
            continue
        raw = re.sub(r'^[0-9a-zA-Z]+:[A-Z]?', '', line.strip(), count=1)
        if result := read(raw, 0):
            return result
    raise ParseError('empty', '抖音没有公开这篇图文的图片或实况片段，请确认作品可公开访问。')


class DouyinNote(BaseParser):
    async def parse_share_url(self, url):
        ident = note_id(url)
        if not ident:
            raise ParseError('unsupported')
        html = await self.get_text('https://www.douyin.com/note/' + ident, follow_redirects=True)
        if any(mark in html for mark in ('请完成验证', '请登录后观看', '安全验证')):
            raise ParseError('restricted', '抖音要求验证或登录，未提供公开图集。')
        selected = _note(html, ident)
        status = selected.get('status')
        if (selected.get('isPrivate') or selected.get('is_private') or
                isinstance(status, dict) and status.get('is_prohibited')):
            raise ParseError('restricted')
        photos, missing = [], 0

        def first(rows, *, video=False):
            urls = []
            for row in rows if isinstance(rows, list) else []:
                address = row.get('src') if isinstance(row, dict) else row
                if isinstance(address, str):
                    address = 'https:' + address if address.startswith('//') else address
                    if permitted(address, self.site):
                        path = urlsplit(address).path.lower()
                        if video and path.endswith(('.jpg', '.jpeg', '.png', '.webp', '.m3u8')):
                            continue
                        if not video and path.endswith(('.jpg', '.jpeg')):
                            return address
                        urls.append(address)
            return urls[0] if urls else ''

        for item in selected['images'][:100]:
            if not isinstance(item, dict):
                continue
            still = first(item.get('urlList') or item.get('url_list'))
            if not still:
                continue
            video = item.get('video') or {}
            streams = video.get('playAddr') or video.get('play_addr') or []
            if isinstance(streams, dict):
                streams = streams.get('url_list') or streams.get('urlList')
            movie = first(streams, video=True)
            if (video or item.get('livePhotoType') in (1, 2) or item.get('clipType') == 5) and not movie:
                missing += 1
            photos.append(ImgInfo(still, live_photo_url=movie))
        if not photos:
            raise ParseError('empty', '抖音未提供这篇图文的公开图片。')
        notes = []
        if len(photos) < len(selected['images']):
            notes.append(f'本次仅取得 {len(photos)} 张可用图片。')
        if missing:
            notes.append(f'其中 {missing} 张实况图未提供片段，可下载静态图片。')
        author = selected.get('authorInfo') or selected.get('author') or {}
        return VideoInfo('', photos[0].url, title=selected.get('desc') or '抖音图集', images=photos,
                         author=VideoAuthor(name=author.get('nickname', '')), notice=' '.join(notes))
