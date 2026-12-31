"""Shared limits and per-member grants. Desktop mode never grants remote access."""
from __future__ import annotations

import hashlib
import os
import re
import time
from collections import OrderedDict
from typing import TYPE_CHECKING
from urllib.parse import unquote_plus, urlsplit

from backend.materials.catalog import DOMAINS, identify

# The desktop setup wizard imports cookies before installing web dependencies.
if TYPE_CHECKING:
    from fastapi import Request

SOURCES = (*DOMAINS,
    'douyin.com', 'iesdouyin.com', 'webcast.amemv.com', 'tiktok.com', 'bilibili.com', 'b23.tv',
    'kuaishou.com', 'kuaishou.cn', 'kwai.com', 'gifshow.com', 'youtube.com', 'youtu.be',
    'weixin.qq.com', 'x.com', 'twitter.com', 'instagram.com', 'twitch.tv',
    'douyu.com', 'huya.com', 'kick.com', 'twitcasting.tv', 'bigo.tv', 'sooplive.co.kr',
    'chzzk.naver.com', 'dailymotion.com', 'facebook.com',
)
MAX_FILE_BYTES = 1024 ** 3
MAX_RECORD_SECONDS = 3600
MAX_METADATA_BYTES = 4 * 1024 ** 2


def shared() -> bool:
    return os.environ.get('XDOWNLOAD_INVITE_MODE') == '1'


def member(request: Request) -> int:
    uid = getattr(request.state, 'member_id', 0)
    if shared() and not uid:
        from fastapi import HTTPException
        raise HTTPException(401, '请先登录。')
    return uid


def require_grant(request: Request, kind: str, value: str):
    uid = member(request)
    if uid and not request.app.state.grants.allows(uid, kind, value):
        from fastapi.responses import JSONResponse
        return JSONResponse({'success': False, 'error_code': 'grant_expired',
                             'error': '媒体链接无效或已过期，请用当前账号重新解析。'}, status_code=403)
    return None


def valid_source(value) -> bool:
    if not isinstance(value, str) or not value or len(value) > 8192:
        return False
    if any(c.isspace() or ord(c) < 32 or c == '\\' for c in value):
        return False
    try:
        url = urlsplit(value)
        host = url.hostname or ''
        if (url.scheme not in ('http', 'https') or not host or url.username is not None
                or url.password is not None or url.port not in (None, 80, 443)):
            return False
    except ValueError:
        return False
    return any(host == domain or host.endswith('.' + domain) for domain in SOURCES)


def valid_live_source(value) -> bool:
    return valid_source(value) and not identify(value)


def source_domain(value: str) -> str:
    if not valid_source(value):
        return ''
    host = urlsplit(value).hostname
    return next(domain for domain in SOURCES if host == domain or host.endswith('.' + domain))


class MediaGrants:
    """Allow the same account to preview only URLs that its parser returned."""
    def __init__(self, capacity=32768):
        self.entries = OrderedDict()
        self.capacity = capacity

    @staticmethod
    def key(owner: int, kind: str, value: str):
        return owner, kind, hashlib.sha256(value.encode()).digest()

    def add(self, owner, kind, value, lifetime=3600, *, source=''):
        if not isinstance(value, str) or not value.startswith(('https://', 'http://')) or len(value) > 16384:
            return
        key = self.key(owner, kind, value)
        self.entries[key] = (time.monotonic() + lifetime, source)
        self.entries.move_to_end(key)
        while len(self.entries) > self.capacity:
            self.entries.popitem(last=False)

    def prune(self) -> None:
        now = time.monotonic()
        for key in [key for key, (expires, _) in self.entries.items() if expires <= now]:
            del self.entries[key]

    def allows(self, owner, kind, value):
        if not isinstance(value, str) or not value or len(value) > 16384:
            return False
        key = self.key(owner, kind, value)
        if self.entries.get(key, (0, ''))[0] <= time.monotonic():
            self.entries.pop(key, None)
            return False
        return True

    def source(self, owner, kind, value):
        if self.allows(owner, kind, value):
            return self.entries[self.key(owner, kind, value)][1]
        return ''

    def parsed(self, owner: int, data: dict, *, live=False):
        kind = 'live' if live else 'media'
        source = data.get('source')
        origin = source if valid_source(source) else ''
        for url in [data.get('url'), data.get('audio_url'), *(data.get('images') or [])]:
            self.add(owner, kind, url, source=origin)
        if not live and data.get('material') and origin:
            self.add(owner, kind, data.get('thumbnail'), source=origin)
            for asset in data.get('assets') or []:
                self.add(owner, 'artwork_hls' if asset.get('kind') == 'playlist' else kind,
                         asset.get('url'), source=origin)
                self.add(owner, kind, asset.get('poster'), source=origin)
            for entry in data.get('entries') or []:
                self.add(owner, kind, entry.get('cover'), source=origin)
        if not live and valid_source(source) and data.get('images'):
            self.add(owner, 'gallery', source)
        for item in data.get('formats') or []:
            if isinstance(item, dict):
                self.add(owner, kind, item.get('url'), source=origin)
                self.add(owner, kind, item.get('audio_url'), source=origin)
                if not live and item.get('delivery') == 'hls':
                    # On-demand HLS uses the same validated manifest proxy as live video.
                    self.add(owner, 'live', item.get('url'))
                if not live and valid_source(source) and item.get('format_id'):
                    self.add(owner, 'format:' + str(item['format_id']), source)

    def playlist(self, owner: int, manifest: str):
        for target in re.findall(r'''/api/live/(?:manifest|media)\?url=([^&\s"']+)''', manifest):
            self.add(owner, 'live', unquote_plus(target), lifetime=600)


def remember_media(request: Request, data: dict, *, live=False):
    if member(request):
        request.app.state.grants.parsed(member(request), data, live=live)
