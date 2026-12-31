"""Read granted files and finite public video artwork. Never pass remote URLs to FFmpeg.

Playlist handling adapted from hiyufan/shizhen 2975710 (see LICENSE).
"""
from __future__ import annotations

import math
import re
import urllib.error
import urllib.request
from urllib.parse import urljoin

from .catalog import CATALOG, PLAYLISTS, identify, permitted

MAX_SOURCE = 300 << 20
MAX_PLAYLIST = 512 << 10
MAX_ARTWORK = 128 << 20


class StudioError(ValueError):
    """A bounded error message suitable for the member who owns this job."""


def attributes(text):
    return {key: value.strip('"') for key, value in re.findall(r'([A-Z0-9-]+)=("[^"]*"|[^,]+)', text)}


def lines(text):
    data = [s.strip() for s in text.lstrip('\ufeff').splitlines() if s.strip()]
    if not data or data[0] != '#EXTM3U' or len(data) > 4096:
        raise StudioError('来源未返回有效的动态视频清单。')
    for row in data:
        if row.startswith(('#EXT-X-KEY:', '#EXT-X-SESSION-KEY:')) and attributes(row).get('METHOD') != 'NONE':
            raise StudioError('来源视频受加密保护，无法处理。')
    return data


def variant(text, base):
    data = lines(text)
    candidates = []
    for idx, row in enumerate(data[:-1]):
        if not row.startswith('#EXT-X-STREAM-INF:') or data[idx + 1].startswith('#'):
            continue
        attrs = attributes(row)
        size = re.fullmatch(r'(\d{1,5})x(\d{1,5})', attrs.get('RESOLUTION', ''))
        if size and 0 < int(size[1]) * int(size[2]) <= 16_777_216:
            quality = int(attrs.get('BANDWIDTH', '0'))
            candidates.append((min(int(size[1]), int(size[2])), quality, urljoin(base, data[idx + 1])))
    if candidates:
        return max(candidates)[-1]
    if '#EXT-X-STREAM-INF:' in text:
        raise StudioError('来源未提供支持的公开视频画质。')
    return ''


def _range(value, previous):
    if not value:
        return None
    match = re.fullmatch(r'([0-9]{1,12})(?:@([0-9]{1,12}))?', value)
    if not match or match[2] is None and previous is None:
        raise StudioError('视频分段缺少有效范围。')
    offset, length = int(match[2] or previous), int(match[1])
    if not 0 < length <= MAX_ARTWORK or offset + length > MAX_SOURCE:
        raise StudioError('视频分段超过大小限制。')
    return offset, length


def parts(text, base):
    data = lines(text)
    if '#EXT-X-ENDLIST' not in data or '#EXT-X-STREAM-INF:' in text:
        raise StudioError('仅支持已完整发布的短视频清单。')
    result, pending, last, previous, seconds = [], '', '', None, 0.0
    for row in data:
        if row.startswith('#EXT-X-MAP:'):
            attrs = attributes(row)
            result.append((urljoin(base, attrs['URI']), _range(attrs.get('BYTERANGE', ''), 0)))
        elif row.startswith('#EXTINF:'):
            duration = float(row.partition(':')[2].partition(',')[0])
            if not math.isfinite(duration) or duration <= 0:
                raise StudioError('视频分段时长无效。')
            seconds += duration
        elif row.startswith('#EXT-X-BYTERANGE:'):
            pending = row.partition(':')[2]
        elif not row.startswith('#'):
            target = urljoin(base, row)
            span = _range(pending, previous if target == last else None)
            result.append((target, span))
            last, previous, pending = target, sum(span) if span else None, ''
    if not 0 < seconds <= 300 or not 1 <= len(result) <= 120 or pending:
        raise StudioError('动态视频超过 5 分钟或分段数量限制。')
    return result


def fetch_file(source, url, path, playlist, check, report, *, limit=MAX_SOURCE):
    """The caller resolves the grant *before* starting the worker and never takes custom headers."""
    from backend.live_api import _safe_urlopen
    key = identify(source)
    site = CATALOG.get(key)
    headers = {'User-Agent': 'Mozilla/5.0', 'Accept-Encoding': 'identity'}
    if site and site.referer:
        headers['Referer'] = site.referer
    elif not site:
        from backend.sharing import source_domain
        origin = {'douyin.com': 'www.douyin.com', 'bilibili.com': 'www.bilibili.com', 'b23.tv': 'www.bilibili.com',
                  'weixin.qq.com': 'channels.weixin.qq.com', 'youtube.com': 'www.youtube.com',
                  'youtu.be': 'www.youtube.com'}.get(source_domain(source))
        if origin:
            headers['Referer'] = 'https://' + origin + '/'

    def request(target, span=None):
        check()
        if site and not permitted(target, site):
            raise StudioError('素材地址与原平台不符。')
        req = urllib.request.Request(target, headers=headers)
        if span:
            req.add_header('Range', f'bytes={span[0]}-{sum(span)-1}')
        return _safe_urlopen(req, timeout=12, site=site)

    def manifest(target):
        with request(target) as res:
            payload = res.read(MAX_PLAYLIST + 1)
            if len(payload) > MAX_PLAYLIST:
                raise StudioError('动态视频清单过大。')
            return payload.decode('utf-8'), res.geturl()

    try:
        if playlist:
            if key not in PLAYLISTS:
                raise StudioError('当前平台不支持处理视频清单。')
            limit = min(limit, MAX_ARTWORK)
            data, base = manifest(url)
            selected = variant(data, base)
            if selected:
                data, base = manifest(selected)
            pieces = parts(data, base)
            if not all(permitted(target, site) for target, _ in pieces):
                raise StudioError('视频片段不属于提供清单的平台。')
        else:
            pieces = [(url, None)]
        with path.open('xb') as out:
            for index, (target, span) in enumerate(pieces):
                with request(target, span) as res:
                    if span and (res.status != 206 or not res.headers.get('Content-Range', '').startswith(
                            f'bytes {span[0]}-{sum(span)-1}/')):
                        raise StudioError('来源没有返回指定的视频片段。')
                    size = int(res.headers.get('Content-Length', '0'))
                    if size < 0 or size + out.tell() > limit:
                        raise StudioError(f'素材超过 {limit >> 20} MiB 的处理上限，可尝试更小的文件。')
                    if res.headers.get('Content-Type', '').lower().startswith(('text/', 'audio/', 'application/json')):
                        raise StudioError('来源未提供可用的视频或图片，请重新解析。')
                    read = 0
                    while chunk := res.read(65536):
                        check()
                        read += len(chunk)
                        if out.tell() + len(chunk) > limit or span and read > span[1]:
                            raise StudioError('视频或素材超出处理上限。')
                        out.write(chunk)
                        report((index + min(1, read / size if size else 0)) / len(pieces))
                    if not read or size and read != size or span and read != span[1]:
                        raise StudioError('素材下载不完整，请重新解析。')
    except StudioError:
        raise
    except urllib.error.HTTPError as exc:
        exc.close()
        raise StudioError('来源未允许读取该素材，链接可能已过期，请重新解析。') from None
    except (OSError, ValueError, KeyError, OverflowError):
        raise StudioError('无法读取公开素材，请稍后重新解析。') from None
