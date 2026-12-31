"""Small, synthetic responses exercise the production routes with no real requests."""
import gzip
import json
import unittest
import zlib
from unittest.mock import patch

import httpx

from backend.materials import artwork, hoyoplay, huaweimusic, wutheringwaves
from backend.materials.base import ImgInfo, VideoInfo
from backend.materials.catalog import CATALOG, identify, permitted
from backend.materials.errors import ParseError
from backend.materials.resolve import normalize, resolve
from backend.sharing import valid_live_source, valid_source


def reply(body='', status=200, **headers):
    if isinstance(body, (dict, list)):
        body = json.dumps(body)
        headers['content-type'] = 'application/json'
    if isinstance(body, str):
        body = body.encode()
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(body))


class Origins(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.calls = []
        self.validate = self.enterContext(patch('backend.live_api._validate_remote_url', return_value=None))

    async def run_case(self, key, url, *responses):
        self.assertEqual(identify(url), key)
        self.assertTrue(valid_source(url))
        self.assertFalse(valid_live_source(url))
        self.calls = []
        queue = list(responses)

        def handle(request):
            self.assertTrue(permitted(str(request.url), CATALOG[key], metadata=True))
            self.assertEqual(request.url.scheme, 'https')
            self.assertNotIn('authorization', request.headers)
            self.assertNotIn('cookie', request.headers)
            self.calls.append(request)
            self.assertTrue(queue, 'unplanned request: ' + request.url.host)
            response = queue.pop(0)
            return response if isinstance(response, httpx.Response) else reply(response)

        with patch('httpx.AsyncHTTPTransport', return_value=httpx.MockTransport(handle)):
            result = await resolve(url, key)
        self.assertEqual(len(queue), 0)
        self.assertEqual(result['material'], key)
        self.assertEqual(result['source'], url)
        return result

    async def test_apple_artwork_not_music_or_recommendations(self):
        video = 'https://play.itunes.apple.com/art/master.m3u8?expires=123'
        art = {'url': 'https://is1.mzstatic.com/art/{w}x{h}.{f}', 'width': 2048, 'height': 1536}
        item = {'title': '无声画面', 'artwork': {'dictionary': art},
                'videoArtwork': {'dictionary': {'Square': {'video': video}}},
                'previews': [{'url': 'https://play.itunes.apple.com/preview.m4a'}]}
        sections = [{'itemKind': 'recommendations', 'items': [{'title': 'other', 'artwork': art}]},
                    {'itemKind': 'containerDetailHeaderLockup', 'items': [item]}]
        data = {'data': [{'data': {'sections': sections}}]}
        page = '<script id="serialized-server-data">' + json.dumps(data) + '</script>'
        result = await self.run_case('applemusic', 'https://music.apple.com/cn/album/test/52?i=11', page)
        self.assertEqual(str(self.calls[0].url), 'https://music.apple.com/cn/album/test/52')
        self.assertEqual(result['images'], ['https://is1.mzstatic.com/art/2048x1536.jpg'])
        self.assertEqual(result['title'], '无声画面')
        self.assertEqual(result['assets'][0]['kind'], 'playlist')
        self.assertEqual(result['assets'][0]['url'], video)
        self.assertNotIn('preview.m4a', str(result))

    async def test_qq_cover_follows_only_album_artwork(self):
        root = 'https://y.gtimg.cn/music/photo_new/'
        page = '<meta property="og:image" content="' + root + 'T002R300x300M000abc.jpg">'
        page += '<meta property="og:title" content="风景 - QQ音乐">'
        header = {'code': 0, 'req': {'code': 0, 'data': {'basicInfo': {'headVideoVid': 'art'}}}}
        origin = 'https://cdn.stream.tencentmusic.com/'
        items = [{'code': 0, 'filetype': i, 'videoType': 8 if i < 3 else 2, 'url': origin + str(i) + '.mp4'}
                 for i in range(1, 4)]
        animation = {'code': 0, 'req': {'code': 0, 'data': {'art': {'duration': 8, 'mp4': items}}}}
        result = await self.run_case('qqmusic', 'https://y.qq.com/n/ryqq/albumDetail/abc', page,
                                     reply(**{'content-type': 'image/jpeg'}), header, animation)
        self.assertEqual(self.calls[1].method, 'HEAD')
        self.assertEqual(result['images'], [root + 'T002M000abc.jpg'])
        self.assertEqual(result['title'], '风景')
        self.assertEqual(result['assets'][0]['url'], origin + '2.mp4')
        self.assertEqual(result['formats'], [])

    async def test_netease_shortlink_keeps_playlist_not_first_song(self):
        page = 'https://music.163.com/#/playlist?id=123'
        response = {'code': 200, 'playlist': {'name': '图册', 'coverImgUrl': 'http://p1.music.126.net/a.jpg?param=80',
                    'tracks': [{'album': {'picUrl': 'https://p1.music.126.net/wrong.jpg'}}]}}
        result = await self.run_case('netease', 'https://163cn.tv/Song', reply(status=302, location=page), response)
        self.assertEqual(result['images'], ['https://p1.music.126.net/a.jpg'])
        self.assertEqual(result['title'], '图册')
        self.assertIn('静态', result['notice'])
        self.assertIn('id=123', str(self.calls[1].url))

    async def test_huawei_song_and_directory(self):
        picture = {'bigImgURL': 'https://ccimg-drcn.dbankcdn.cn/0.jpg',
                   'dynamicImgURL': 'https://contentcenter-drcn.dbankcdn.cn/img/pub_1/HW-Music_DynamicCover_100_1/a.webp'}
        song = {'contentID': '42', 'contentName': '花', 'picture': picture}
        base = {'result': {'resultCode': '000000'}}
        directory = {'musicListDetail': {'contentID': 'hi', 'totalCount': 25}, 'songSimpleInfos': [song] * 20}
        rows = await self.run_case('huaweimusic', huaweimusic.page_url('playlist', 'hi'),
                                   dict(base, musicListInfoEx=directory))
        self.assertTrue(rows['next_page'].endswith('start=20'))
        self.assertEqual(len(rows['entries']), 20)
        result = await self.run_case('huaweimusic', rows['entries'][0]['url'], dict(base, songInfo=song))
        self.assertEqual([x['kind'] for x in result['assets']], ['image', 'animation'])
        self.assertEqual(result['assets'][1]['url'], picture['dynamicImgURL'])

    async def test_steam_item_and_next_page(self):
        folder = 'https://store.steampowered.com/points/shop/c/avatar/cluster/1'
        item = {'defid': 123, 'appid': 45, 'community_item_class': 14,
                'community_item_data': {'animated': True, 'item_image_small': 'frame.png',
                                        'item_image_large': 'preview.png', 'item_title': '星星'}}
        data = {'response': {'definitions': [item], 'total_count': 103, 'next_cursor': 'ab+c='}}
        directory = await self.run_case('steam', folder, data)
        self.assertTrue(directory['next_page'].endswith('?cursor=ab%2Bc%3D'))
        self.assertEqual(directory['entry_total'], 103)
        self.assertEqual(len(directory['entries']), 1)
        url = directory['entries'][0]['url']
        self.assertTrue(url.endswith('/app/45/reward/123'))
        result = await self.run_case('steam', url, data)
        self.assertEqual(result['title'], '星星')
        from backend import media_api
        with patch.object(media_api, '_cache', {}):
            media_api._cache_put('7:parse:' + folder, {'success': True, 'data': directory})
            self.assertIsNone(media_api._steam_directory_item(8, url))
            self.assertIsNone(media_api._steam_directory_item(7, url.replace('/45/', '/55/')))
            self.assertEqual(media_api._steam_directory_item(7, url)['data'], result)
            with patch('backend.media_api.time.monotonic', return_value=10 ** 20):
                self.assertIsNone(media_api._steam_directory_item(7, url))
        self.assertTrue(result['images'][0].endswith('/45/frame.png'))
        self.assertEqual(result['assets'][0]['kind'], 'animation')
        with self.assertRaisesRegex(ParseError, '没有返回'):
            await self.run_case('steam', url.replace('app/45', 'app/46'), data)

    async def test_steam_slow_directory_retries_once_without_losing_the_cursor(self):
        url = 'https://store.steampowered.com/points/shop/c/avatar/cluster/0?cursor=c%2B1%3D'
        row = {'defid': 22, 'appid': 77, 'community_item_class': 15,
               'community_item_data': {'animated': True, 'item_image_small': 'a.gif', 'item_title': '星星'}}
        data = {'response': {'definitions': [row], 'next_cursor': 'd+2=', 'total_count': 120}}
        queries = []

        def slow(request):
            self.assertEqual(request.url.host, 'api.steampowered.com')
            self.assertEqual(request.headers['accept-encoding'], 'gzip')
            queries.append(json.loads(request.url.params['input_json']))
            if len(queries) == 1:
                raise httpx.ReadTimeout('slow')
            return reply(gzip.compress(json.dumps(data).encode()), **{'content-encoding': 'gzip'})

        with patch('httpx.AsyncHTTPTransport', return_value=httpx.MockTransport(slow)):
            result = await resolve(url, 'steam')
        self.assertEqual([q['count'] for q in queries], [100, 20])
        self.assertEqual([q['cursor'] for q in queries], ['c+1='] * 2)
        self.assertIn('20', result['notice'])
        self.assertTrue(result['next_page'].endswith('?cursor=d%2B2%3D'))
        for status in (401, 403, 429):
            with self.assertRaises(ParseError):
                await self.run_case('steam', url, reply(status=status))
            self.assertEqual(len(self.calls), 1)

    async def test_selected_game_only(self):
        root = 'https://launcher-webstatic.mihoyo.com/'
        art = {'background': {'url': root + 'photo.jpg'}, 'video': {'url': root + 'movie.webm'}}
        rows = [{'game': {'biz': 'nap_cn'}, 'backgrounds': [{'theme': {'url': root + 'other.jpg'}}]},
                {'game': {'biz': 'hk4e_cn'}, 'backgrounds': [art, art]}]
        result = await self.run_case('hoyoplay', hoyoplay.game_url('genshin'),
                                     {'retcode': 0, 'data': {'game_info_list': rows}})
        self.assertEqual(result['images'], [root + 'photo.jpg'])
        self.assertEqual(result['formats'][0]['ext'], 'webm')
        self.assertEqual(result['url'], root + 'movie.webm')

    async def test_gzip_waves(self):
        root = 'https://hw-pcdownload-qcloud.aki-game.net/'
        data = {'functionSwitch': 1, 'backgroundFileType': 2,
                'backgroundFile': root + 'a.mp4', 'firstFrameImage': root + 'b.jpg'}
        config = json.dumps({'functionCode': {'background': 'v1'}}).encode()
        result = await self.run_case('wutheringwaves', wutheringwaves.CONFIG_URL,
                                     reply(gzip.compress(config), **{'content-encoding': 'gzip'}),
                                     reply(zlib.compress(json.dumps(data).encode()), **{'content-encoding': 'deflate'}))
        self.assertEqual(result['images'], [root + 'b.jpg'])
        self.assertEqual(result['url'], root + 'a.mp4')
        self.assertTrue(self.calls[-1].url.path.endswith('/background/v1/en.json'))

    async def test_redbook_matches_note_and_live_photo(self):
        ident = 'a12b345678901234abcdef12'
        page = 'https://www.xiaohongshu.com/explore/' + ident
        root = 'https://sns.xhscdn.com/'
        img = {'urlDefault': root + 'thumbnail.jpeg', 'urlOriginal': root + 'a.jpg', 'livePhoto': True,
               'stream': {'h264': [{'masterUrl': root + 'a.mp4', 'width': 720, 'height': 1280}]}}
        note = {'noteId': ident, 'title': '实况', 'imageList': [img, {'urlDefault': root + 'b.webp'}]}

        def document():
            state = {'note': {'noteDetailMap': {ident: {'note': note}}}}
            return '<script>window.__INITIAL_STATE__=' + json.dumps(state) + '</script>'

        result = await self.run_case('redbook', 'https://xhslink.com/a/link', reply(status=302, location=page), document())
        self.assertEqual(result['images'], [root + 'a.jpg', root + 'b.webp'])
        self.assertEqual(result['assets'][0]['paired'], root + 'a.mp4')
        self.assertEqual(result['assets'][1]['kind'], 'video')
        note['type'] = 'video'
        with self.assertRaisesRegex(ParseError, '封面'):
            await self.run_case('redbook', page, document())
        note['video'] = {'media': {'stream': {'h264': [{'masterUrl': root + str(n) + '.mp4', 'height': n}
                                                       for n in (720, 1080)]}}}
        result = await self.run_case('redbook', page, document())
        self.assertEqual([f['height'] for f in result['formats']], [1080, 720])
        self.assertFalse(result['images'])
        note['noteId'] = '999999999999'
        with self.assertRaisesRegex(ParseError, '对应笔记'):
            await self.run_case('redbook', page, document())

    async def test_public_ai_video_only(self):
        url = 'https://jimeng.jianying.com/activities/reflux/mproject?id=125'
        metadata = {'video_id': '125', 'video_url': 'https://v.jimeng.com/movie.mp4'}
        response = {'err_no': 0, 'data': {'page_info': {'creation': {'metadata': metadata}}}}
        result = await self.run_case('jimeng', url, response)
        self.assertEqual(result['url'], metadata['video_url'])
        metadata['video_id'] = '126'
        with self.assertRaises(ParseError):
            await self.run_case('jimeng', url, response)
        video = 'https://v.doubao.com/clip.mp4'
        url = 'https://www.doubao.com/video-sharing?share_id=42&video_id=' + 'a' * 32
        result = await self.run_case('doubao', url, {'code': 0, 'data': {'play_info': {'main': video, 'width': 1080}}})
        self.assertEqual(result['url'], video)
        with self.assertRaisesRegex(ParseError, '聊天'):
            await self.run_case('doubao', 'https://www.doubao.com/chat/415')

    async def test_pinterest_image_and_public_hls(self):
        url = 'https://www.pinterest.com/pin/12345/'
        pin = {'id': '12345', 'images': {'orig': {'url': 'https://i.pinimg.com/originals/a.png'}}}
        body = {'resource_response': {'data': pin}}
        result = await self.run_case('pinterest', 'https://pin.it/abc', reply(status=302, location=url), body)
        self.assertEqual(result['images'], ['https://i.pinimg.com/originals/a.png'])
        playlist = 'https://v.pinimg.com/movies/movie.m3u8?sign=one'
        pin['videos'] = {'video_list': {'V_HLS': {'url': playlist, 'height': 720}}}
        result = await self.run_case('pinterest', url, body)
        self.assertEqual(result['formats'], [])
        self.assertEqual(result['images'], [])
        self.assertEqual(result['assets'][0]['kind'], 'playlist')
        self.assertEqual(result['assets'][0]['url'], playlist)
        pin['videos']['video_list']['MP4'] = {'url': 'https://v.pinimg.com/movie.mp4'}
        result = await self.run_case('pinterest', url, body)
        self.assertEqual(result['url'], 'https://v.pinimg.com/movie.mp4')

    async def test_community_photos_and_static_pixiv(self):
        photo = 'https://upload-bbs.miyoushe.com/new.gif?a=1&b=2'
        post = {'post': {'post_id': '92', 'images': [photo, photo]}, 'user': {'nickname': '创作者'}}
        result = await self.run_case('miyoushe', 'https://www.miyoushe.com/ys/#/article/92',
                                     {'retcode': 0, 'data': {'post': post}})
        self.assertEqual(result['images'], [photo])
        self.assertEqual(result['assets'][0]['kind'], 'animation')
        photo = 'https://i.pximg.net/test.png'
        url = 'https://www.pixiv.net/en/artworks/2468'
        result = await self.run_case('pixiv', url, {'body': {'id': '2468', 'title': '草稿'}},
                                     {'body': [{'urls': {'original': photo}}]})
        self.assertEqual(result['images'], [photo])
        with self.assertRaises(ParseError):
            await self.run_case('pixiv', url, {'body': {'id': '2468', 'xRestrict': 1}})
        photo = 'https://img-sketch.pixiv.net/a.jpg'
        item = {'id': 9, 'is_public': True, 'media': [{'photo': {'original': {'url': photo}}}]}
        page = await self.run_case('sketch', 'https://sketch.pixiv.net/@artist',
                                   {'data': {'items': [item, dict(item, id=10, is_public=False)]}})
        self.assertEqual(len(page['entries']), 1)
        result = await self.run_case('sketch', page['entries'][0]['url'], {'data': {'item': item}})
        self.assertEqual(result['images'], [photo])

    async def test_emoji_variants(self):
        code = 'a1' * 12
        files = [{'name': f'{size}x.webp', 'format': 'WEBP', 'width': size * 32} for size in (1, 4, 2)]
        row = {'id': code, 'animated': True, 'host': {'url': '//cdn.7tv.app/emote/' + code, 'files': files}}
        result = await self.run_case('seventv', 'https://7tv.app/emotes/' + code, row)
        self.assertTrue(result['assets'][0]['url'].endswith('/4x.webp'))
        result = await self.run_case('bttv', 'https://betterttv.com/emotes/' + code, {'id': code, 'imageType': 'gif'})
        self.assertEqual(result['assets'][0]['ext'], 'gif')
        urls = {str(i): f'//cdn.frankerfacez.com/a/{i}.png' for i in (1, 4, 2)}
        result = await self.run_case('ffz', 'https://www.frankerfacez.com/emoticon/100-demo',
                                     {'emote': {'id': 100, 'urls': urls}})
        self.assertTrue(result['assets'][0]['url'].endswith('/4.png'))
        package = {'id': '1' * 18, 'stickers': [{'id': str(i) * 18, 'format_type': i} for i in (1, 2, 3, 4)]}
        result = await self.run_case('discord', 'https://discord.com/sticker-packs/' + package['id'],
                                     {'sticker_packs': [package]})
        self.assertEqual([x['ext'] for x in result['assets']], ['png', 'png', 'gif'])
        row = {'id': 124, 'animationUrl': 'https://stickershop.line-scdn.net/clip.png'}
        result = await self.run_case('line', 'https://line.me/S/sticker/123',
                                     "<div data-preview='" + json.dumps(row) + "'></div>")
        self.assertEqual(result['assets'][0]['kind'], 'animation')

    async def test_telegram_only_public_matching_post(self):
        url = 'https://t.me/sample/1'
        media = 'https://cdn1.cdn-telegram.org/video.mp4'
        page = ('<div class="tgme_widget_message" data-post="sample/1">'
                '<div class="tgme_widget_message_video_player"><video src="' + media + '"></video></div></div>')
        result = await self.run_case('telegram', url, page)
        self.assertEqual(result['url'], media)
        with self.assertRaises(ParseError):
            await self.run_case('telegram', url, page.replace('sample/1', 'other/5'))
        with self.assertRaisesRegex(ParseError, '私有'):
            await self.run_case('telegram', 'https://t.me/c/123/42')
        self.assertFalse(self.calls)

    async def test_threads_mixed_media_of_the_selected_post(self):
        images = [{'url': f'https://cdn.cdninstagram.com/{n}.jpg', 'width': n, 'height': n} for n in (30, 300, 60)]
        media = 'https://video.fbcdn.net/a.mp4'
        post = {'code': 'hello', 'media_type': 8, 'user': {'username': 'artist'},
                'carousel_media': [{'media_type': 1, 'image_versions2': {'candidates': images}},
                                   {'media_type': 2, 'video_versions': [{'url': media}]}]}
        script = '<script type="application/json">' + json.dumps([dict(post, code='other'), post]) + '</script>'
        result = await self.run_case('threads', 'https://threads.net/@user/post/hello', script)
        self.assertEqual(result['url'], media)
        self.assertEqual(result['uploader'], 'artist')
        self.assertEqual(result['images'], [images[1]['url']])

    async def test_weibo_live_pair_and_quality(self):
        pair = 'https://video.weibo.com/media/play?livephoto=42'
        picture = {'type': 'livephoto', 'video': pair, 'original': {'url': '//ww1.sinaimg.cn/o.jpg'}}
        tracks = [{'play_info': {'url': f'https://v.weibocdn.com/{n}.mp4', 'height': n}} for n in (480, 1080)]
        tracks.append({'play_info': {'url': 'https://ww1.sinaimg.cn/other.jpg', 'mime': 'image/jpeg'}})
        data = {'pics': [picture], 'text': '画面', 'page_info': {'media_info': {'playback_list': tracks}}}
        result = await self.run_case('weibo', 'https://weibo.com/123/AbcD', data)
        self.assertEqual(result['assets'][0]['paired'], pair)
        self.assertEqual([f['height'] for f in result['formats']], [1080, 480])
        self.assertNotIn('other.jpg', str(result))

    async def test_wechat_article_not_channels(self):
        url = 'https://mp.weixin.qq.com/s/Abc_1'
        data = {'content_noencode': '<img data-src="https://mmbiz.qpic.cn/test/640?wx_fmt=jpeg">'
                                    '<iframe data-mpvid="v1"></iframe>', 'title': '我的文章',
                'video_page_infos': [{'video_id': 'v1', 'mp_video_trans_info': [
                    {'url': 'https://v.video.qq.com/clip.mp4', 'width': 720, 'height': 1280}]}]}
        result = await self.run_case('wechat_mp', url, '<script>window.cgiDataNew = ' + json.dumps(data) + ';</script>')
        self.assertEqual(result['images'], ['https://mmbiz.qpic.cn/test/0?wx_fmt=jpeg'])
        self.assertEqual(result['url'], 'https://v.video.qq.com/clip.mp4')
        self.assertFalse(identify('https://weixin.qq.com/sph/example'))
        with self.assertRaisesRegex(ParseError, '验证'):
            await self.run_case('wechat_mp', url, '未知错误')

    async def test_eslite_product(self):
        img = 'https://s.eslite.com/p.jpg'
        data = {'product_guid': '42', 'photos': [{'position': 1, 'original_path': img}],
                'descriptions': [{'description': '<video src="https://s2.eslite.com/media.mp4"></video>'}]}
        result = await self.run_case('eslite', 'https://www.eslite.com/product/42', data)
        self.assertEqual(result['images'], [img])
        self.assertEqual(result['url'], 'https://s2.eslite.com/media.mp4')

    async def test_redirect_and_response_bounds(self):
        url = 'https://www.xiaohongshu.com/explore/123456781234'
        for status, message in [(403, '登录'), (429, '频率'), (404, '不存在')]:
            with self.assertRaisesRegex(ParseError, message):
                await self.run_case('redbook', url, reply(status=status))
            self.assertEqual(len(self.calls), 1)
        with self.assertRaisesRegex(ParseError, '同一平台'):
            await self.run_case('redbook', url, reply(status=302, location='https://example.org/'))
        with self.assertRaisesRegex(ParseError, '频率'):
            await self.run_case('redbook', url, reply(status=302, location=url, **{'set-cookie': 'id=test; Path=/'}),
                                reply(status=429))
        for content, message in [(gzip.compress(b'a' * (4 * 1024**2 + 1)), '过大'),
                                 (gzip.compress(b'a')[:-2], '不完整'), (b'not gzip', '无效')]:
            with self.assertRaisesRegex(ParseError, message):
                await self.run_case('redbook', url, reply(content, **{'content-encoding': 'gzip'}))
        self.validate.side_effect = ValueError('not public')
        with self.assertRaisesRegex(ParseError, 'DNS'):
            await self.run_case('redbook', url)
        self.assertFalse(self.calls)

    def test_no_preview_as_video_or_cross_platform_media(self):
        url = 'https://i.pinimg.com/cover.jpg'
        for video in (url, 'https://example.org/video.mp4', 'https://cdn.steamstatic.com/file.mp4', ''):
            with self.assertRaises(ParseError):
                normalize('https://pinterest.com/pin/1/', 'pinterest', VideoInfo(video, url))
        self.assertFalse(permitted('https://name@cdn.steamstatic.com/a.mp4', CATALOG['steam']))
        self.assertFalse(permitted('https://cdn.steamstatic.com.other.org/a.mp4', CATALOG['steam']))
        self.assertFalse(permitted('https://cdn.steamstatic.com:999/a.mp4', CATALOG['steam']))
        for key, site in CATALOG.items():
            with self.subTest(key=key):
                self.assertFalse(permitted('https://example.org/a.mp4', site, metadata=True))
                self.assertFalse(permitted('http://127.0.0.1/', site, metadata=True))

    def test_opaque_source_and_real_download_extension(self):
        from backend.media_api import _attachment_filename
        source = 'https://mp.weixin.qq.com/s/PostExample'
        opaque = 'https://mmbiz.qpic.cn/post/0'
        for cover in [opaque, opaque + '?wx_fmt=png', opaque + '.mp3', opaque + '%2Epng']:
            with self.assertRaises(ParseError):
                normalize(source, 'wechat_mp', VideoInfo(cover, opaque))
        photo = opaque + '?wx_fmt=png'
        info = VideoInfo('', '', images=[ImgInfo(photo, live_photo_url=opaque + '?wx_fmt=jpg'), ImgInfo(opaque + '.mp3')])
        result = normalize(source, 'wechat_mp', info)
        self.assertEqual(result['images'], [photo])
        self.assertEqual(result['assets'][0]['ext'], 'png')
        self.assertFalse(result['assets'][0]['paired'])
        self.assertEqual(_attachment_filename('图文', 'image/webp', photo, extension_hint='.png'), '图文.webp')

    async def test_material_download_rejects_cover_audio_or_playlist_as_video(self):
        from backend.media_api import _proxy_stream
        from unittest.mock import Mock
        from email.message import Message
        for mime in ('image/jpeg', 'audio/mp4', 'application/vnd.apple.mpegurl'):
            response = Mock(headers=Message())
            response.headers['Content-Type'] = mime
            with (patch('backend.media_api.shared', return_value=True),
                  patch('backend.media_api._safe_urlopen', return_value=response)):
                result = await _proxy_stream('https://v.pinimg.com/clip', download=True, extension_hint='.mp4',
                                             site=CATALOG['pinterest'])
                self.assertEqual(result.status_code, 415)
                response.close.assert_called_once()

    def test_playlist_requires_finite_public_video(self):
        master = '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=640x360\nlow.m3u8\n'
        master += '#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=1280x720\nhigh.m3u8\n'
        url = 'https://v.pinimg.com/video/playlist.m3u8'
        self.assertEqual(artwork.variant(master, url), 'https://v.pinimg.com/video/high.m3u8')
        media = '#EXTM3U\n#EXTINF:3,\npart.ts\n#EXT-X-ENDLIST'
        for text in (media.replace('#EXT-X-ENDLIST', ''), media.replace('3,', '301,'),
                     media.replace('#EXTINF', '#EXT-X-KEY:METHOD=AES-128,URI="key"\n#EXTINF')):
            with self.assertRaises(artwork.StudioError):
                artwork.parts(text, url)


    async def test_douyin_note_uses_id_and_preserves_real_pair(self):
        url = 'https://www.douyin.com/note/123456'
        photo = '//p3.douyinpic.com/first.jpeg?signature=abc%2B123'
        clip = 'https://v9.douyinvod.com/clip.mp4?sign=example'
        note = {'awemeId': '123456', 'desc': '星空', 'authorInfo': {'nickname': '甲'},
                'images': [{'urlList': ['https://img.douyinpic.com/preview.webp', photo],
                            'video': {'playAddr': [{'src': clip}]}},
                           {'urlList': ['https://p3.douyinpic.com/next.jpeg'], 'clipType': 5}],
                'music': {'playUrl': {'urlList': ['https://v9.douyinvod.com/skip.mp3']}}}
        row = '1e:' + json.dumps([dict(note, awemeId='2468', desc='其他作品'), note]) + '\n'
        page = ''.join(f'<script>self.__pace_f.push([1,{json.dumps(chunk)}])</script>'
                       for chunk in (row[:60], row[60:]))
        result = await self.run_case('douyin_note', url, page)
        self.assertEqual(result['title'], '星空')
        self.assertEqual(result['images'][0], 'https:' + photo)
        self.assertEqual(len(result['images']), 2)
        self.assertEqual(result['assets'][0]['paired'], clip)
        self.assertIn('1 张实况图', result['notice'])
        self.assertNotIn('skip.mp3', str(result))
        with self.assertRaises(ParseError):
            await self.run_case('douyin_note', url.replace('123456', '8888'), page)
        with self.assertRaisesRegex(ParseError, '要求验证'):
            await self.run_case('douyin_note', url, '<title>安全验证</title>')
        self.assertTrue(valid_live_source('https://live.douyin.com/123456'))
        self.assertFalse(identify('https://www.douyin.com/video/123456'))

    async def test_douyin_mobile_short_link(self):
        from backend.materials.errors import LiveShare
        from backend.materials.resolve import expand_douyin

        async def expand_to(target):
            def redirect(req):
                self.assertEqual(str(req.url), 'https://v.douyin.com/aBCd/')
                return reply(status=302, location=target)
            with patch('httpx.AsyncHTTPTransport', return_value=httpx.MockTransport(redirect)):
                return await expand_douyin('https://v.douyin.com/aBCd/?track=1')
        with self.assertRaises(LiveShare) as err:
            await expand_to('https://webcast.amemv.com/douyin/webcast/reflow/42?extra=1')
        self.assertEqual(err.exception.room, 'https://webcast.amemv.com/douyin/webcast/reflow/42')
        self.assertEqual(await expand_to('https://www.iesdouyin.com/share/slides/12/?a=1'),
                         'https://www.douyin.com/note/12')
        self.assertEqual(await expand_to('https://www.iesdouyin.com/share/video/12/?a=1'),
                         'https://www.douyin.com/video/12')
        with self.assertRaises(ParseError):
            await expand_to('https://example.org/share/video/12')
        with self.assertRaises(ParseError):
            await expand_to('https://www.douyin.com/login')
