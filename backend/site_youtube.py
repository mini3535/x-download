"""Describe missing YouTube formats using only the original platform."""
from __future__ import annotations

import asyncio
import re
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.responses import JSONResponse

from backend.wechat import _feed_json

_ID = re.compile(r'[a-zA-Z0-9_-]{11}')
_WEB_HOSTS = {'youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com'}


def video_id(url: str) -> str:
    """Accept a single watch page, not a channel, playlist or arbitrary redirect."""
    if not isinstance(url, str) or len(url) > 8192 or re.search(r'[\s\\\x00-\x1f]', url):
        return ''
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ''
    if parsed.scheme not in ('https', 'http') or parsed.netloc.lower() != parsed.hostname:
        return ''
    path = parsed.path.removesuffix('/')
    query = parse_qs(parsed.query, keep_blank_values=True)
    if parsed.hostname == 'youtu.be' and 'v' not in query:
        key = path.removeprefix('/')
    elif parsed.hostname in _WEB_HOSTS:
        if path == '/watch' and len(query.get('v', [])) == 1:
            key = query['v'][0]
        elif 'v' not in query and re.fullmatch('/(?:shorts|live|embed)/[^/]+', path):
            key = path.split('/')[-1]
        else:
            return ''
    else:
        return ''
    return key if _ID.fullmatch(key) else ''


def _text(value, limit=512):
    if not isinstance(value, str) or len(value) > limit or re.search(r'[\ud800-\udfff]', value):
        return ''
    return value.strip()


def _short(key):
    return 'https://youtu.be/' + key


async def _public_info(key: str) -> dict:
    # Never embed remote HTML or return an arbitrary thumbnail URL.
    async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
        data = await _feed_json(client, 'GET', 'https://www.youtube.com/oembed',
                                params={'url': _short(key), 'format': 'json'})
    if not isinstance(data, dict) or data.get('type') != 'video' or data.get('provider_name') != 'YouTube':
        return {}
    title = _text(data.get('title'))
    if not title or not re.search(r'https://www\.youtube\.com/embed/' + re.escape(key) + r'[?"\s]',
                                  _text(data.get('html'), 8192)):
        return {}
    return dict(platform='youtube', source=_short(key), title=title, uploader=_text(data.get('author_name')),
                thumbnail='https://i.ytimg.com/vi/' + key + '/hqdefault.jpg')


async def youtube_preview_response(url: str, reason: str) -> JSONResponse | None:
    """An error or metadata-only response must never become a download grant."""
    key = video_id(url)
    if not key:
        return None
    reason = reason.lower().replace('’', "'")
    info = None
    if any(marker in reason for marker in ('private video', 'members-only', 'age-restricted', 'confirm your age',
                                            'not available in your country', 'copyright', 'drm', 'http error 429',
                                            'http error 403', 'http error 401', 'premium only', 'paid content')):
        return None  # Let the standard access error handler stop here.
    if "sign in to confirm you're not a bot" in reason:
        code = 'youtube_verification'
        message = 'YouTube 要求验证本站服务器，未提供可下载的画质。请在 YouTube 打开原视频。'
    elif reason == 'no_public_formats' or 'no video formats found' in reason:
        code = 'youtube_no_formats'
        message = 'YouTube 没有提供本站可用的视频画质，无法预览或下载。'
        try:
            info = await asyncio.wait_for(_public_info(key), timeout=7)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError, OSError, asyncio.TimeoutError):
            pass
    else:
        return None
    return JSONResponse({'success': False, 'error_code': code, 'error': message,
                         'preview_url': _short(key), 'data': info or None}, status_code=422)
