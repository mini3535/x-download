"""Explicit origin policies. New artwork sources never go through a generic extractor."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Platform:
    label: str
    parser: str
    pages: str
    media: str
    api: str = ''
    referer: str = ''


CATALOG = {
    # Only note paths use this parser. Other Douyin pages retain their live / ordinary video handling.
    'douyin_note': Platform('抖音图集', 'douyin.DouyinNote', '',
                            'douyinpic.com douyinvod.com douyinstatic.com byteimg.com bytecdn.cn douyin.com',
                            'douyin.com iesdouyin.com webcast.amemv.com', 'https://www.douyin.com/'),
    'redbook': Platform('小红书', 'redbook.RedBook', 'xiaohongshu.com xhslink.com rednote.com',
                        'xhscdn.com xiaohongshu.com rednote.com', referer='https://www.xiaohongshu.com/'),
    'weibo': Platform('微博', 'weibo.WeiBo', 'weibo.com weibo.cn t.cn',
                      'sinaimg.cn weibocdn.com weibo.com sina.com.cn', referer='https://weibo.com/'),
    'threads': Platform('Threads', 'threads.Threads', 'threads.com threads.net', 'cdninstagram.com fbcdn.net'),
    'pinterest': Platform('Pinterest', 'pinterest.Pinterest',
                          'pinterest.com pinterest.co.uk pinterest.ca pinterest.de pinterest.fr pinterest.jp '
                          'pinterest.com.au pinterest.es pinterest.it pinterest.co.kr pinterest.pt pinterest.ch '
                          'pinterest.at pinterest.nz pinterest.com.mx pin.it', 'pinimg.com'),
    'jimeng': Platform('即梦', 'ai_video.Jimeng', 'jimeng.jianying.com', 'byteimg.com jimeng.com jianying.com',
                       referer='https://jimeng.jianying.com/'),
    'doubao': Platform('豆包', 'ai_video.Doubao', 'doubao.com', 'doubao.com douyinpic.com',
                       referer='https://www.doubao.com/'),
    'applemusic': Platform('Apple Music', 'applemusic.AppleMusic', 'music.apple.com', 'mzstatic.com itunes.apple.com'),
    'qqmusic': Platform('QQ 音乐', 'music.QQMusic', 'y.qq.com', 'y.gtimg.cn y.qq.com stream.tencentmusic.com',
                        referer='https://y.qq.com/'),
    'netease': Platform('网易云音乐', 'music.NetEaseMusic', 'music.163.com 163cn.tv', 'music.126.net',
                        referer='https://music.163.com/'),
    'huaweimusic': Platform('华为音乐', 'huaweimusic.HuaweiMusic',
                            'portal-drcn.music.dbankcloud.cn portal-drcn.music.cloud.huawei.com '
                            'api-drcn.music.hicloud.com portal-drcn.music.hicloud.com url.cloud.huawei.com',
                            'contentcenter-drcn.dbankcdn.cn ccimg-drcn.dbankcdn.cn image.tingmall.com'),
    'steam': Platform('Steam', 'steam.Steam', 'store.steampowered.com steamcommunity.com s.team',
                      'steamstatic.com steamusercontent.com', 'api.steampowered.com'),
    'hoyoplay': Platform('HoYoPlay', 'hoyoplay.HoYoPlay', 'hyp-api.mihoyo.com', 'launcher-webstatic.mihoyo.com'),
    'wutheringwaves': Platform('鸣潮', 'wutheringwaves.WutheringWaves', 'prod-alicdn-gamestarter.kurogame.com',
                               'hw-pcdownload-qcloud.aki-game.net pcdownload-huoshan.aki-game.net'),
    'miyoushe': Platform('米游社', 'miyoushe.MiYouShe', 'miyoushe.com', 'upload-bbs.miyoushe.com upload-bbs.mihoyo.com',
                         referer='https://www.miyoushe.com/'),
    'wechat_mp': Platform('微信公众号', 'wechat_mp.WeChatMP', 'mp.weixin.qq.com',
                          'qpic.cn qlogo.cn video.qq.com tc.qq.com weixin.qq.com'),
    'sketch': Platform('Pixiv Sketch', 'pixiv_sketch.PixivSketch', 'sketch.pixiv.net', 'img-sketch.pixiv.net',
                       referer='https://sketch.pixiv.net/'),
    'pixiv': Platform('Pixiv', 'pixiv.Pixiv', 'pixiv.net', 'pximg.net', referer='https://www.pixiv.net/'),
    'telegram': Platform('Telegram', 'telegram_post.TelegramPost', 't.me telegram.me telegram.dog',
                         'cdn-telegram.org telegram-cdn.org t.me'),
    'discord': Platform('Discord', 'discord.Discord', 'discord.com cdn.discordapp.com media.discordapp.net',
                         'cdn.discordapp.com media.discordapp.net'),
    'seventv': Platform('7TV', 'emotes.SevenTV', '7tv.app 7tv.io', 'cdn.7tv.app'),
    'bttv': Platform('BetterTTV', 'emotes.BetterTTV', 'betterttv.com', 'cdn.betterttv.net', 'api.betterttv.net'),
    'ffz': Platform('FrankerFaceZ', 'emotes.FrankerFaceZ', 'frankerfacez.com', 'cdn.frankerfacez.com'),
    'line': Platform('LINE', 'line.Line', 'line.me', 'stickershop.line-scdn.net'),
    'eslite': Platform('诚品线上', 'eslite.Eslite', 'eslite.com', 's.eslite.com s2.eslite.com'),
}
COVERS = frozenset({'applemusic', 'qqmusic', 'netease', 'huaweimusic'})
PLAYLISTS = frozenset({'applemusic', 'steam', 'pinterest'})
DOMAINS = {host: name for name, platform in CATALOG.items() for host in platform.pages.split()}


def note_id(url):
    p = urlsplit(url)
    if p.hostname in ('www.douyin.com', 'douyin.com', 'www.iesdouyin.com', 'iesdouyin.com'):
        if match := re.fullmatch(r'/(?:note|share/(?:slides|note))/([0-9]{1,24})/?', p.path):
            return match[1]
    return ''


def identify(url):
    try:
        if note_id(url):
            return 'douyin_note'
        host = urlsplit(url).hostname or ''
    except (ValueError, TypeError):
        return ''
    return next((key for domain, key in DOMAINS.items() if host == domain or host.endswith('.' + domain)), '')


def permitted(url, site, *, metadata=False):
    if not isinstance(url, str) or not 1 <= len(url) <= 16384 or re.search(r'[\s\\\x00-\x1f\x7f\ud800-\udfff]', url):
        return False
    try:
        p = urlsplit(url)
        if (p.scheme not in ('https', 'http') or not p.hostname or p.username is not None or
                p.port not in (None, 80, 443) or not re.fullmatch(r'[a-z0-9.-]+', p.hostname)):
            return False
    except ValueError:
        return False
    domains = site.media.split()
    if metadata:
        domains += site.pages.split() + site.api.split()
    return any(p.hostname == domain or p.hostname.endswith('.' + domain) for domain in domains)
