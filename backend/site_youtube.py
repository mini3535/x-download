"""Opt-in public YouTube support for the authenticated Linux site only.

The client receives per-member media handles. Provider URLs, signatures, job IDs
and format selectors stay in memory on the server, never in the browser or logs.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextlib import AsyncExitStack
from dataclasses import dataclass
import json
from pathlib import Path
import re
import secrets
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from backend.download_names import attachment_header, download_filename
from backend.member_downloads import charge_download
from backend.sharing import MAX_FILE_BYTES, member
from backend.wechat import _feed_json, _movie_duration, _track_size

_API = 'https://ynvan.com/api'
_ID = re.compile(r'[a-zA-Z0-9_-]{11}')
_WEB_HOSTS = {'youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com'}
_MAX_OFFERS = 128
_MAX_RESULTS = 64
_PREFIX = 32768
_JOB_LIMIT = 600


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


def _integer(value, limit):
    return value if type(value) is int and 0 < value <= limit else 0


def _short(key):
    return 'https://youtu.be/' + key


def _error(code, message, status=422, **more):
    return JSONResponse(dict(success=False, error_code=code, error=message, **more), status_code=status)


def _provider_failure(reply, original):
    # Classify known failures locally. Provider messages may contain links,
    # request details or arbitrary text and must not reach the workbench.
    code = reply.get('code') if isinstance(reply, dict) else None
    message = _text(reply.get('msg')) if isinstance(reply, dict) else ''
    if code in (429, '429'):
        return _error('youtube_provider_busy', '备用服务限制了请求频率，请稍后再试。', **original)
    if code in (401, 403, '401', '403'):
        return _error('youtube_provider_denied', '备用服务拒绝了本次请求，请在 YouTube 查看作品。', **original)
    if message.startswith(('平台暂时限制了服务器的访问', '平台限制了服务器的访问')):
        return _error('youtube_provider_restricted', '平台暂时限制了秋源图的访问，未取得视频。请稍后重试或在 YouTube 观看。', **original)
    return _error('youtube_provider_empty', '备用服务暂时未提供视频，请稍后再试。', **original)


async def _public_info(key: str) -> dict:
    # Only offer an alternative for an independently confirmed public video.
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


def _signature(data, value):
    signatures = data.get('sig')
    if isinstance(signatures, dict) and value:
        sig = _text(signatures.get(value), 256)
        if sig and re.fullmatch(r'[a-zA-Z0-9._~-]+', sig):
            return sig
    return ''


def _preview_address(data):
    value = _text(data.get('video_url'), 8192)
    parsed = urlsplit(value)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.hostname != parsed.netloc.lower()
            or not parsed.hostname.endswith('.googlevideo.com') or parsed.path != '/videoplayback'
            or parsed.fragment or re.search(r'[\s\\\x00-\x1f]', value)):
        return ''
    sig = _signature(data, value)
    return _API + '/proxy?' + urlencode({'url': value, 'sig': sig}) if sig else ''


def _is_mp4(response):
    return (response.headers.get('content-encoding', 'identity').lower() == 'identity'
            and response.headers.get('content-type', '').split(';')[0].lower().strip() in (
                'video/mp4', 'application/mp4', 'application/octet-stream'))


def _validate_header(prefix, duration=None, dimensions=None):
    size = _track_size(prefix)
    seconds = _movie_duration(prefix)
    if prefix[4:8] != b'ftyp' or not size or not seconds or (dimensions and size != dimensions):
        raise ValueError('视频格式或分辨率不匹配')
    if duration and abs(seconds - duration) > max(3, duration * 0.01):
        raise ValueError('视频时长不匹配')
    return {**size, 'duration': seconds}


async def _probe(client, address, duration):
    async with client.stream('GET', address, headers={'Range': f'bytes=0-{_PREFIX - 1}',
                                                      'Accept-Encoding': 'identity'}) as response:
        response.raise_for_status()
        if not _is_mp4(response) or response.status_code not in (200, 206):
            raise ValueError('预览没有返回媒体')
        size = response.headers.get('content-length', '')
        if response.status_code == 206:
            match = re.fullmatch(r'bytes 0-([0-9]{1,15})/([0-9]{1,15})', response.headers.get('content-range', ''))
            if not match or int(match[1]) + 1 != min(_PREFIX, int(match[2])):
                raise ValueError('预览范围无效')
            size = match[2]
        if not re.fullmatch('[0-9]{1,15}', size) or not 0 < int(size) <= MAX_FILE_BYTES:
            raise ValueError('预览长度无效')
        prefix = bytearray()
        async for part in response.aiter_bytes(8192):
            prefix.extend(part)
            if len(prefix) >= _PREFIX:
                break
        if len(prefix) != min(_PREFIX, int(size)):
            raise ValueError('预览数据不完整')
        return {**_validate_header(prefix, duration), 'filesize': int(size),
                'vcodec': 'avc1' if b'avc1' in prefix else 'mp4'}


def _job_json(response):
    # Called by the single download worker. Never log or reflect upstream text.
    response.raise_for_status()
    body = bytearray()
    for chunk in response.iter_bytes(16384):
        body.extend(chunk)
        if len(body) > 65536:
            raise ValueError('任务响应过大')
    job = json.loads(body)
    if not isinstance(job, dict):
        raise ValueError('任务响应无效')
    return job


@dataclass(frozen=True, repr=False)
class Download:
    source: str
    signature: str
    spec: str
    width: int
    height: int
    duration: float
    title: str

    def save(self, directory: Path, progress) -> Path:
        # No remote preparation occurs until the member chooses this quality.
        until = time.monotonic() + _JOB_LIMIT
        payload = {'page_url': self.source, 'sig': self.signature, 'format_spec': self.spec, 'title': 'video'}
        with httpx.Client(timeout=35, trust_env=False, headers={'Accept-Encoding': 'identity'}) as client:
            with client.stream('POST', _API + '/download', json=payload) as response:
                job = _job_json(response)
            job_id = _text(job.get('id'), 128)
            if not re.fullmatch(r'[a-zA-Z0-9_-]{6,128}', job_id):
                raise ValueError('无法创建任务')
            endpoint = _API + '/jobs/' + job_id
            while job.get('status') in ('queued', 'running'):
                if time.monotonic() >= until:
                    raise TimeoutError('等待视频处理超时')
                fraction = job.get('progress')
                percent = 40 * fraction if type(fraction) in (int, float) and 0 < fraction <= 1 else 1
                progress(dict(phase=f'正在准备 {min(self.width, self.height)}P 视频', percent=max(1, percent)))
                time.sleep(2)
                client.cookies.clear()
                with client.stream('GET', endpoint) as response:
                    job = _job_json(response)
                if job.get('id') != job_id:
                    raise ValueError('任务不匹配')
            if job.get('status') != 'done':
                raise ValueError('所选清晰度不可用')
            total = _integer(job.get('filesize'), MAX_FILE_BYTES)
            if not total:
                raise ValueError('下载文件超出限制或长度无效')
            client.cookies.clear()
            with client.stream('GET', endpoint + '/file', headers={'Accept-Encoding': 'identity'}) as response:
                response.raise_for_status()
                if (response.status_code != 200 or not _is_mp4(response)
                        or response.headers.get('content-length', str(total)) != str(total)):
                    raise ValueError('视频文件不完整')
                output = directory / 'video.mp4'
                start = last = time.monotonic()
                written = 0
                with output.open('xb') as file:
                    for part in response.iter_bytes(65536):
                        if not written:
                            _validate_header(part, self.duration, {'width': self.width, 'height': self.height})
                        written += len(part)
                        if written > total:
                            raise ValueError('下载文件超出限制')
                        file.write(part)
                        now = time.monotonic()
                        if now >= until:
                            raise TimeoutError('视频下载超时')
                        if now - last >= .4 or written == total:
                            speed = written / max(.01, now - start)
                            progress(dict(phase='正在接收视频', percent=40 + 59 * written / total,
                                          downloaded_bytes=written, total_bytes=total, speed=speed,
                                          eta=(total - written) / speed))
                            last = now
                if written != total:
                    raise ValueError('视频文件不完整')
                return output


@dataclass(frozen=True, repr=False)
class _Offer:
    expires: float
    info: dict
    token: str
    primary_error_code: str


@dataclass(repr=False)
class _Result:
    expires: float
    preview: str
    size: int
    filename: str
    downloads: dict[str, Download]
    source: str = ''
    title: str = ''


def _matches(data, info):
    if not isinstance(data, dict) or data.get('source') != 'youtube' or data.get('incomplete'):
        return False
    key = video_id(info['source'])
    if (video_id(data.get('share_url')) != key or video_id(data.get('page_url')) != key
            or not isinstance(data.get('author'), dict)):
        return False
    name = _text(data['author'].get('name'))
    title = _text(data.get('title'))
    return bool(name and name == info['uploader'] and title and title.split() == info['title'].split())


def _formats(data, preview, source, token, title):
    # Every row plays the verified preview. An HD option is a separate server
    # job, never a higher resolution label on the same download.
    local = '/api/youtube/preview/' + token
    rows = [dict(preview, format_id='yt-preview', url=local, delivery='site_preview', ext='mp4')]
    downloads = {}
    signature = _signature(data, source)
    variants = data.get('formats')
    if signature and isinstance(variants, list):
        seen = {(preview['width'], preview['height'])}
        for idx, fmt in enumerate(variants[:16]):
            if not isinstance(fmt, dict) or fmt.get('ext') != 'mp4' or fmt.get('has_drm'):
                continue
            width, height = (_integer(fmt.get(k), 16384) for k in ('width', 'height'))
            spec = _text(fmt.get('format_spec'), 1024)
            estimate = _integer(fmt.get('filesize'), MAX_FILE_BYTES)
            if (not width or not height or (width, height) in seen or not spec or not spec.isprintable()
                    or (fmt.get('filesize') is not None and fmt.get('filesize') != 0 and not estimate)):
                continue
            seen.add((width, height))
            key = f'ytweb-{token}-{idx}'
            downloads[key] = Download(source, signature, spec, width, height, preview['duration'], title)
            fps = fmt.get('fps')
            codec = _text(fmt.get('codec'), 32)
            rows.append(dict(format_id=key, width=width, height=height, url=local, delivery='site_job',
                             ext='mp4', vcodec=codec if re.fullmatch(r'[a-zA-Z0-9.]+', codec) else '',
                             filesize_approx=estimate or None,
                             fps=fps if type(fps) in (int, float) and 0 < fps <= 240 else None))
    rows.sort(key=lambda item: min(item['width'], item['height']), reverse=True)
    return local, rows, downloads


class PublicYouTube:
    """Per-application, event-loop-owned and bounded. Workers get immutable jobs."""
    def __init__(self):
        self.offers = OrderedDict()
        self.results = OrderedDict()

    def forget_offer(self, owner: int, url: str):
        self.offers.pop((owner, video_id(url)), None)

    def prune(self):
        now = time.monotonic()
        for cache in (self.offers, self.results):
            while cache:
                value = next(iter(cache.values()))
                if value.expires > now:
                    break
                cache.popitem(last=False)

    async def offer(self, owner: int, url: str, reason: str):
        key = video_id(url)
        if not key or not owner:
            return None
        self.offers.pop((owner, key), None)
        reason = reason.lower().replace('’', "'")
        if any(s in reason for s in ('private video', 'members-only', 'age-restricted', 'confirm your age',
                                     'not available in your country', 'copyright', 'drm', 'http error 429',
                                     'http error 403', 'http error 401', 'premium only', 'paid content')):
            return None
        if "sign in to confirm you're not a bot" in reason:
            code = 'youtube_verification'
            message = 'YouTube 要求验证本站服务器，未返回可下载的画质。登录本站不会登录 YouTube。'
        elif reason == 'no_public_formats' or 'no video formats found' in reason:
            code = 'youtube_no_formats'
            message = '已识别 YouTube 作品，当前没有可用的公开下载版本。'
        else:
            return None
        try:
            info = await asyncio.wait_for(_public_info(key), timeout=7)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError, OSError):
            info = {}
        if not info:
            return _error(code, message, preview_url=_short(key))
        self.prune()
        offer_id = secrets.token_hex(16)
        self.offers[owner, key] = _Offer(time.monotonic() + 600, info, offer_id, code)
        self.offers.move_to_end((owner, key))
        if len(self.offers) > _MAX_OFFERS:
            self.offers.popitem(last=False)
        return _error(code, message, can_retry_youtube=True, youtube_offer=offer_id, preview_url=_short(key), data=info)

    async def resolve(self, owner: int, url: str, offer_id: str):
        key = video_id(url)
        self.prune()
        offer = self.offers.get((owner, key))
        if not key or not offer or not owner or offer_id != offer.token:
            return _error('youtube_offer_expired', '确认已过期或链接已更改，请先重新解析。', 403,
                          preview_url=_short(key) if key else '')
        del self.offers[owner, key]
        info = offer.info
        source = info['source']
        original = dict(preview_url=source, data=info, primary_error_code=offer.primary_error_code)
        try:
            async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
                reply = await asyncio.wait_for(_feed_json(client, 'GET', _API + '/parse',
                                                          params={'url': source}), timeout=35)
                if not isinstance(reply, dict) or reply.get('code') != 200 or not reply.get('data'):
                    return _provider_failure(reply, original)
                data = reply['data']
                if not _matches(data, info):
                    return _error('youtube_mismatch', '备用结果无法与公开作品核对，已停止解析。', **original)
                address = _preview_address(data)
                duration = data.get('duration')
                if not address or type(duration) not in (int, float) or not 0 < duration < 86400:
                    return _error('youtube_provider_empty', '备用服务没有返回有效的公开视频。', **original)
                client.cookies.clear()
                preview = await asyncio.wait_for(_probe(client, address, duration), timeout=20)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in (401, 403, 429):
                return _provider_failure({'code': status}, original)
            return _error('youtube_provider_network', '备用服务响应异常，请稍后再试。', **original)
        except (httpx.HTTPError, OSError):
            return _error('youtube_provider_network', '未能从备用服务取得视频，请稍后再试。', **original)
        except (ValueError, RecursionError, httpx.InvalidURL):
            return _error('youtube_media', '备用视频没有通过文件检查，已停止解析。', **original)
        token = secrets.token_hex(16)
        local, rows, downloads = _formats(data, preview, source, token, info['title'])
        size = min(preview['width'], preview['height'])
        self.prune()
        self.results[owner, token] = _Result(time.monotonic() + 900, address, preview['filesize'],
                                             download_filename(info['title'], '.mp4'), downloads, source, info['title'])
        if len(self.results) > _MAX_RESULTS:
            self.results.popitem(last=False)
        return JSONResponse({'success': True, 'data': dict(info, url=local, formats=rows, youtube_resolver='public',
                                                           duration=preview['duration'], preview_resolution=size)})

    def download(self, owner, source, format_id):
        match = re.fullmatch(r'ytweb-([0-9a-f]{32})-\d{1,2}', format_id)
        self.prune()
        if not match or not (result := self.results.get((owner, match[1]))):
            return None
        item = result.downloads.get(format_id)
        return item if item and item.source == source else None

    async def stream(self, request: Request, token: str, download: int = 0):
        self.prune()
        result = self.results.get((member(request), token))
        if not result:
            return _error('grant_expired', '此预览已失效，请重新解析作品。', 403)
        return await _stream_preview(request, result, bool(download))



def _byte_range(header: str, size: int) -> tuple[int, int]:
    if header is None:
        return 0, size - 1
    match = re.fullmatch('bytes=([0-9]{0,15})-([0-9]{0,15})', header.strip(), re.I)
    if not match or not any(match.groups()):
        raise ValueError('无效范围')
    if not match[1]:
        start, end = max(0, size - int(match[2])), size - 1
    else:
        start = int(match[1])
        end = min(size - 1, int(match[2])) if match[2] else size - 1
    if start > end:
        raise ValueError('无效范围')
    return start, end


class _PreviewStream(StreamingResponse):
    def __init__(self, stack, *args, **kwargs):
        self.stack = stack
        super().__init__(*args, **kwargs)

    async def __call__(self, scope, receive, send):
        # Also release the upstream connection when a player seeks or disconnects.
        async with self.stack:
            await super().__call__(scope, receive, send)


async def _stream_preview(request, result, download):
    # Only use our own measured length and a single, normalized byte range.
    # HEAD does not start another transfer or expose the upstream URL.
    requested = request.headers.get('range')
    try:
        start, end = _byte_range(requested, result.size)
    except ValueError:
        return Response(status_code=416, headers={'Content-Range': f'bytes */{result.size}'})
    length = end - start + 1
    interval = f'bytes {start}-{end}/{result.size}'
    headers = {'Content-Length': str(length), 'Accept-Ranges': 'bytes'}
    if download:
        headers['Content-Disposition'] = attachment_header(result.filename)
    if requested:
        headers['Content-Range'] = interval
    status = 206 if requested else 200
    if request.method == 'HEAD':
        return Response(status_code=status, headers=headers, media_type='video/mp4')

    charge = charge_download(request, result.source, result.title or result.filename) if download else None
    if isinstance(charge, JSONResponse):
        return charge
    reply = await _fetch_preview(result, start, end, length, interval, status, headers)
    return charge.response(reply) if charge else reply


async def _fetch_preview(result, start, end, length, interval, status, headers):
    async with AsyncExitStack() as stack:
        try:
            client = await stack.enter_async_context(httpx.AsyncClient(timeout=30, trust_env=False))
            upstream = await stack.enter_async_context(client.stream('GET', result.preview, headers={
                'Range': f'bytes={start}-{end}', 'Accept-Encoding': 'identity'}))
            valid_range = ((upstream.status_code == 206 and upstream.headers.get('content-range') == interval)
                           or (upstream.status_code == 200 and length == result.size))
            if (not valid_range or not _is_mp4(upstream)
                    or upstream.headers.get('content-length', str(length)) != str(length)):
                return _error('youtube_media', '无法取得该段视频，请重新解析。', 502)
        except (httpx.HTTPError, OSError):
            return _error('youtube_provider_network', '预览连接中断，请稍后重试。', 502)

        async def body():
            remaining = length
            try:
                async for chunk in upstream.aiter_bytes(65536):
                    remaining -= len(chunk)
                    if remaining < 0:
                        return
                    yield chunk
                    if not remaining:
                        return
            except (httpx.HTTPError, OSError):
                # The declared length tells the player the transfer is incomplete.
                return

        return _PreviewStream(stack.pop_all(), body(), status_code=status, headers=headers, media_type='video/mp4')
