# Adapted from hiyufan/shizhen 2975710. MIT license in this directory.
import asyncio
import dataclasses
import json
import re
import zlib
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from .errors import ParseError


@dataclasses.dataclass
class VideoAuthor:
    """
    视频作者信息
    """

    # 作者ID
    uid: str = ""

    # 作者昵称
    name: str = ""

    # 作者头像
    avatar: str = ""


@dataclasses.dataclass
class ImgInfo:
    """
    图集图片信息
    """

    # 图片url
    url: str = ""

    # livephoto 视频地址
    live_photo_url: str = ""

    # 可直接用来显示缩略图的页面图片
    preview_url: str = ""


@dataclasses.dataclass
class FormatInfo:
    """同一视频的下载档位；url 为直链，format_spec 为服务端下载选择器。"""

    # 展示名, 如 1080p / 音频
    label: str = ""

    # yt-dlp 的 -f 表达式
    format_spec: str = ""

    # 文件扩展名
    ext: str = "mp4"

    # 视频高度, 音频为 0
    height: int = 0

    # 预估大小（字节）, 未知为 0
    filesize: int = 0

    # 直链（抖音 / 小红书这类平台直接给出多档地址时用）; 为空则表示需要 yt-dlp 按 format_spec 下载
    url: str = ""

    # 编码说明, 如 "H.265"
    codec: str = ""

    width: int = 0
    fps: float = 0
    bitrate: int = 0  # bit/s；不同编码的码率不代表相同的画质


@dataclasses.dataclass
class MediaAsset:
    """同一套装里的独立素材；不属于同一视频的清晰度，也不是原生实况配对。"""

    url: str
    label: str = ""
    kind: str = "image"  # image / animation / video / archive / file
    cover_url: str = ""
    ext: str = ""  # TGS 等原始格式不能按普通图片下载


@dataclasses.dataclass
class ContentEntry:
    """目录中的可选作品或外部引用，不是可直接下载的媒体。"""

    url: str
    title: str = ""
    cover_url: str = ""
    kind: str = "artwork"
    available: bool = True


@dataclasses.dataclass
class VideoInfo:
    """
    视频信息
    """

    # 视频播放地址
    video_url: str

    # 视频封面地址
    cover_url: str

    # 视频标题
    title: str = ""

    # 图集图片地址列表
    images: list[ImgInfo] = dataclasses.field(default_factory=list)

    # 视频作者信息
    author: VideoAuthor = dataclasses.field(default_factory=VideoAuthor)

    # ---- 以下为本项目扩展字段, 上游解析器不填也没关系 ----

    # 来源平台标识, 见 VideoSource
    source: str = ""

    # 原始页面地址（yt-dlp 站点服务端下载时需要）
    page_url: str = ""

    # 时长（秒）, 未知为 0
    duration: float = 0

    # 视频尺寸, 未知为 0
    width: int = 0
    height: int = 0

    # 需要服务端合并下载的清晰度选项
    formats: list[FormatInfo] = dataclasses.field(default_factory=list)

    # 直链需要附带的请求头（Referer / Cookie 等）
    video_headers: dict[str, str] = dataclasses.field(default_factory=dict)

    # 给用户看的一句说明：平台不给的那部分是什么、怎么办（页面上显示在结果标题下面）
    notice: str = ""

    assets: list[MediaAsset] = dataclasses.field(default_factory=list)
    entries: list[ContentEntry] = dataclasses.field(default_factory=list)
    next_page_url: str = ""
    entry_total: int = 0
    content_kind: str = "media"  # media / directory / document / live

    video_fps: float = 0
    video_bitrate: int = 0
    video_codec: str = ""
    video_ext: str = "mp4"

    # 附加媒体查询未完成，已有媒体仍可下载。Web 按失败结果的短周期缓存。
    incomplete: bool = False


def json_in_html(html: str, pattern: str, what: str) -> Any:
    """页面里内嵌的 JSON（pattern 的第一个分组）；找不到就是页面结构变了。"""
    match = re.search(pattern, html, re.S)
    if not match or not match.group(1).strip():
        raise ParseError("parse", f"页面里没找到{what}")
    return json.loads(match.group(1).strip())


class BaseParser:
    """One short, bounded public visit. Page scripts, cookies and caller headers are never imported."""
    def __init__(self, site, client):
        self.site, self.client = site, client
        self.requests_left = 22
        self.remaining = 8 << 20

    @staticmethod
    def ua(os='windows'):
        if os.lower() == 'ios':
            return ('Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 '
                    '(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1')
        return ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
                '(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36')

    def get_default_headers(self):
        return {'User-Agent': self.ua()}

    async def fetch(self, method, url, *, headers=None, follow_redirects=False, want_location=False, compressed=False, **kw):
        from backend.live_api import _validate_remote_url
        from .catalog import permitted

        headers = {**(headers or self.get_default_headers()), 'Accept-Encoding': 'gzip' if compressed else 'identity'}
        for _ in range(5):
            if not permitted(url, self.site, metadata=True):
                raise ParseError('restricted', '来源地址超出了这个平台的公开范围。')
            # The parser constructs API calls itself. No proxy or credentials from the server environment.
            parsed = urlsplit(url)
            url = parsed._replace(scheme='https', netloc=parsed.hostname, fragment='').geturl()
            if parsed.hostname == 'passport.weibo.com' or parsed.path.startswith(('/login', '/website-login/', '/404/sec_')):
                raise ParseError('restricted', '平台要求登录或验证，未提供公开素材。')
            if self.requests_left <= 0:
                raise ParseError('too_large', '这个页面需要过多请求，请打开单个作品再试。')
            self.requests_left -= 1
            try:
                await asyncio.to_thread(_validate_remote_url, url)
            except ValueError:
                raise ParseError('network', '来源域名未解析到公网地址。请管理员运行 x diagnose 检查 DNS。') from None
            # httpx keeps cookies even when redirects are followed manually. All visits here are anonymous.
            self.client.cookies.clear()
            async with self.client.stream(method, url, headers=headers, **kw) as res:
                if res.is_redirect:
                    target = urljoin(str(res.url), res.headers.get('location', ''))
                    if not permitted(target, self.site, metadata=True):
                        raise ParseError('restricted', '分享链接没有指向同一平台的公开作品。')
                    if want_location:
                        return target
                    if not follow_redirects or method not in ('GET', 'HEAD'):
                        raise ParseError('restricted')
                    url, kw = target, {}
                    continue
                if res.status_code in (401, 403, 429):
                    raise ParseError('restricted', '来源限制了请求频率，请稍后重试。' if res.status_code == 429
                                     else '来源要求登录或验证，未提供公开素材。')
                res.raise_for_status()
                if want_location:
                    return ''
                if method == 'HEAD':
                    return res
                # A few CDNs cache gzip even when the client requests identity. Bound both
                # wire bytes and decompressed bytes before handing them to an HTML/JSON parser.
                encoding = res.headers.get('content-encoding', 'identity').lower().strip()
                if encoding not in ('', 'identity', 'gzip', 'deflate'):
                    raise ParseError('parse', '来源未返回可读取的页面格式。')
                decoder = (zlib.decompressobj(31 if encoding == 'gzip' else 15)
                           if encoding in ('gzip', 'deflate') else None)
                data, wire = bytearray(), 0
                budget = min(self.remaining, 4 << 20)
                try:
                    async for chunk in res.aiter_raw(65536):
                        wire += len(chunk)
                        if wire > 4 << 20:
                            raise ParseError('too_large', '作品信息过大，请使用单个作品链接。')
                        if decoder:
                            chunk = decoder.decompress(chunk, max(1, budget - len(data) + 1))
                        self.remaining -= len(chunk)
                        if self.remaining < 0 or len(data) + len(chunk) > budget:
                            raise ParseError('too_large', '作品信息过大，请使用单个作品链接。')
                        data.extend(chunk)
                except zlib.error:
                    raise ParseError('parse', '来源返回的压缩数据无效。') from None
                if decoder and (not decoder.eof or decoder.unused_data):
                    raise ParseError('parse', '来源返回的压缩数据不完整。')
                result_headers = {'Content-Type': res.headers.get('Content-Type', 'application/octet-stream')}
                return httpx.Response(res.status_code, content=bytes(data), headers=result_headers, request=res.request)
        raise ParseError('unsupported', '分享链接跳转过多，请复制具体作品的地址。')

    async def get_json(self, url: str, **kw):
        return (await self.fetch('GET', url, **kw)).json()

    async def post_json(self, url: str, **kw):
        return (await self.fetch('POST', url, **kw)).json()

    async def get_text(self, url: str, **kw):
        return (await self.fetch('GET', url, **kw)).text

    async def redirect_target(self, url: str, headers=None):
        return await self.fetch('GET', url, headers=headers, want_location=True)
