"""Public Pixiv still illustrations and manga pages."""
import re
from urllib.parse import urlsplit

from .base import BaseParser, VideoInfo, ImgInfo, VideoAuthor
from .errors import ParseError


class Pixiv(BaseParser):
    def get_default_headers(self):
        return {'Referer': 'https://www.pixiv.net/', 'User-Agent': self.ua()}

    async def parse_share_url(self, url):
        match = re.fullmatch(r'/(?:[a-z-]+/)?artworks/([1-9]\d{0,14})/?', urlsplit(url).path)
        if not match:
            raise ParseError('unsupported', '请打开 Pixiv 的单篇公开插画或漫画后复制链接。')
        ident = match[1]
        api = 'https://www.pixiv.net/ajax/illust/' + ident
        work = (await self.get_json(api)).get('body') or {}
        if str(work.get('id')) != ident or work.get('xRestrict') or work.get('isMasked') or work.get('isUnlisted'):
            raise ParseError('restricted', '该作品没有可匿名访问的公开原图。')
        if work.get('illustType') == 2:
            raise ParseError('unsupported', '暂不支持 Pixiv 动图帧包。')
        pages = (await self.get_json(api + '/pages')).get('body') or []
        photos = [ImgInfo(url=x['urls']['original']) for x in pages[:100] if (x.get('urls') or {}).get('original')]
        if not photos:
            raise ParseError('empty')
        return VideoInfo('', photos[0].url, title=work.get('title', ''), images=photos,
                         author=VideoAuthor(name=work.get('userName', '')),
                         notice='仅展示前 100 页。' if len(pages) > 100 else '')
