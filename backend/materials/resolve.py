"""Map the selected public extractors into x-download's playback, gallery and asset model."""
from __future__ import annotations

import asyncio
import importlib
import re
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

from .base import FormatInfo
from .catalog import CATALOG, COVERS, PLAYLISTS, identify, permitted
from .errors import ParseError
from .quality import number


def _text(value, limit=160):
    return re.sub(r'[\x00-\x1f\ud800-\udfff]', '', str(value or ''))[:limit].strip()


_PICTURES = frozenset({'jpg', 'jpeg', 'png', 'apng', 'gif', 'webp', 'avif', 'heic'})
_CLIPS = frozenset({'webm', 'mov', 'mp4'})
_VIDEOS = _CLIPS | {'m3u8'}


def _extension(url, hint, kind):
    parsed = urlsplit(url)
    suffix = unquote(parsed.path).lower().rsplit('.', 1)[-1]
    if suffix in _PICTURES or suffix in _VIDEOS:
        return suffix
    if suffix in {'m4a', 'aac', 'mp3', 'ogg', 'flac', 'wav', 'json', 'svg', 'html'}:
        return ''
    # Many WeChat articles end an image URL in /0 and use wx_fmt instead of a suffix.
    fmt = parse_qs(parsed.query).get('wx_fmt', [''])[0].lower()
    if fmt in _PICTURES:
        return fmt
    if hint in _PICTURES or hint in _VIDEOS:
        return hint
    return 'mp4' if kind == 'video' else 'jpg'


def normalize(source, key, info):
    site = CATALOG[key]
    title = _text(info.title, 512) or site.label
    images, formats, assets, entries = [], [], [], []
    taken = set()
    notices = [_text(info.notice, 256)] if info.notice else []

    def media(url):
        if not permitted(url, site):
            return ''
        return url

    def page(url):
        return url if permitted(url, site, metadata=True) and identify(url) == key else ''

    def add(url, label, kind, hint='', poster='', paired=''):
        if not media(url) or url in taken or hint == 'json' or kind not in ('image', 'animation', 'video'):
            return
        ext = _extension(url, hint, kind)
        if not ext or (kind == 'video' and (ext not in _VIDEOS or url == poster)) or (kind == 'image' and ext not in _PICTURES):
            return
        if ext in ('gif', 'apng') or (key == 'steam' and ext == 'png'):
            kind = 'animation'
        if ext == 'm3u8':
            # Only the short, unencrypted artwork / trailer reader may load these.
            if key not in PLAYLISTS:
                return
            kind = 'playlist'
        if not media(paired) or paired == url or _extension(paired, '', 'video') not in _CLIPS:
            paired = ''
        taken.add(url)
        item = dict(url=url, label=_text(label, 90), kind=kind, ext=ext, poster=media(poster), paired=paired)
        assets.append(item)
        return item

    tracks = list(info.formats)
    if info.video_url:
        tracks.insert(0, FormatInfo(url=info.video_url, width=info.width, height=info.height, fps=info.video_fps,
                                    bitrate=info.video_bitrate, codec=info.video_codec, ext=info.video_ext))
    for item in tracks[:32]:
        url = media(item.url)
        if not url or url in taken or url == info.cover_url:
            continue
        ext = _extension(url, item.ext, 'video')
        if key in COVERS or ext == 'm3u8':
            add(url, item.label or ('动态封面' if key in COVERS else '视频'), 'video', ext, info.cover_url)
        elif ext in _CLIPS:
            taken.add(url)
            formats.append(dict(url=url, width=int(number(item.width)), height=int(number(item.height)),
                                fps=number(item.fps), tbr=number(item.bitrate)/1000, vcodec=_text(item.codec, 36),
                                quality=_text(item.label, 60), filesize=int(number(item.filesize)), ext=ext,
                                http_headers={'Referer': site.referer} if site.referer else {}))
    for item in info.images[:100]:
        label = '静态封面' if key in COVERS and len(info.images) == 1 else f'图片 {len(images)+1}'
        if photo := add(item.url, label, 'image', paired=item.live_photo_url):
            images.append(item.url)
            if photo['paired']:
                add(photo['paired'], f'实况片段 {len(images)}', 'video', 'mp4', item.url)
    for item in info.assets[:200]:
        add(item.url, item.label or f'素材 {len(assets)+1}', item.kind, item.ext, item.cover_url)
    for item in info.entries[:100]:
        if page(item.url) and item.available:
            entry = dict(url=item.url, title=_text(item.title) or site.label, cover=media(item.cover_url))
            if key == 'steam' and item.kind == 'avatar_file' and entry['cover']:
                entry['avatar_file'] = True
            entries.append(entry)
    if not (formats or assets or entries):
        raise ParseError('empty', '来源没有提供可用的公开图片或视频。封面预览不能作为视频下载。')
    if len(info.images) > 100 or len(info.assets) > 200 or len(info.entries) > 100:
        notices.append('内容较多，本次只列出部分素材。')
    if key in COVERS and not notices and not entries and not any(x['kind'] != 'image' for x in assets):
        notices.append('这次只取得静态封面，平台未提供可用的动态封面。')
    return dict(platform=key, material=key, source=source, title=title, uploader=_text(info.author.name),
                thumbnail=media(info.cover_url), duration=number(info.duration), type='video' if formats else 'assets',
                formats=formats, url=formats[0]['url'] if formats else '', images=images, assets=assets,
                entries=entries, next_page=page(info.next_page_url), notice=' '.join(notices),
                entry_total=int(number(info.entry_total)))


async def _visit(url, key, *, short_link=False):
    site = CATALOG[key]
    module, cls = site.parser.split('.')
    parser = getattr(importlib.import_module('.' + module, __package__), cls)
    try:
        transport = httpx.AsyncHTTPTransport(trust_env=False, retries=1, limits=httpx.Limits(max_connections=4))
        async with asyncio.timeout(24), httpx.AsyncClient(timeout=10, trust_env=False, follow_redirects=False,
                                                         transport=transport) as client:
            visit = parser(site, client)
            if short_link:
                from .douyin import expand
                return await expand(visit, url)
            info = await visit.parse_share_url(url)
        return normalize(url, key, info)
    except ParseError:
        raise
    except httpx.HTTPStatusError as exc:
        raise ParseError('deleted' if exc.response.status_code in (404, 410) else 'network') from None
    except (httpx.TimeoutException, TimeoutError):
        raise ParseError('network', f'等待{site.label}响应超时，请稍后重试。') from None
    except (httpx.HTTPError, OSError):
        raise ParseError('network', f'服务器无法连接{site.label}，请稍后重试。') from None
    except (ValueError, IndexError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        raise ParseError('parse', f'{site.label}未返回可读取的作品数据，请确认链接有效并可公开访问。') from None


async def resolve(url, key):
    return await _visit(url, key)


async def expand_douyin(url):
    return await _visit(url, 'douyin_note', short_link=True)
