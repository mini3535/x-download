"""Offline regression tests for the parsing boundary in the Linux package."""
import asyncio
import os
from pathlib import Path
import socket
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import media_api as media
from backend.sharing import MediaGrants

TIKTOK = 'https://www.tiktok.com/@artist/video/1234567890123456789'
X = 'https://x.com/artist/status/1234567890/'
PHOTO = 'https://pbs.twimg.com/media/example.jpg'
VIDEO = 'https://video.twimg.com/ext_tw_video/example/vid/1280x720/a.mp4'


class LocalParsingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='1', XDOWNLOAD_WECHAT_PUBLIC='1',
                                     XDOWNLOAD_WECHAT_ASK='1'))
        self.enterContext(patch.object(media, '_cache', {}))
        self.app = FastAPI()
        self.app.state.grants = MediaGrants()

        @self.app.middleware('http')
        async def fixture(request, call_next):
            request.state.member_id = 1
            return await call_next(request)

        self.app.include_router(media.router)
        self.client = self.enterContext(TestClient(self.app))
        self.network = self.enterContext(patch.object(socket, 'getaddrinfo', side_effect=AssertionError('offline')))

    def tearDown(self):
        self.network.assert_not_called()

    def test_platform_detection_does_not_follow_hostnames_in_parameters(self):
        source = 'https://youtu.be/TestClip_01'
        watch = 'https://www.youtube.com/watch?v=TestClip_01&next=weixin.qq.com&via=kuaishou.com#tracking'
        data = dict(source=source, url='https://example.googlevideo.com/sample.mp4', formats=[])
        with patch.object(media, '_ytdlp_extract', return_value=data) as local:
            for route, url in [('parse', watch), ('info', source + '?si=private'), ('ytdlp', watch)]:
                result = self.client.post('/api/' + route, json={'url':url, 'youtube_public':True})
                self.assertEqual(result.json(), {'success':True, 'data':data})
            local.assert_called_once_with(source)
            self.assertEqual(list(media._cache), ['1:parse:' + source])
        with patch.object(media, '_ytdlp_extract', return_value={}) as local:
            self.client.post('/api/download', json={'url':watch})
            local.assert_called_once_with(source)

    def test_mp_weixin_routes_articles_and_channel_shares_separately(self):
        article = 'https://mp.weixin.qq.com/s/PostExample'
        channel = 'https://weixin.qq.com/sph/Example_123'
        picture = 'https://mmbiz.qpic.cn/example/0?wx_fmt=png'
        post = dict(source=article, material='wechat_mp', images=[picture])
        work = dict(source=channel, url='https://finder.video.qq.com/example.mp4')
        with (patch('backend.materials.resolve.resolve', return_value=post) as resolve,
              patch.object(media, 'parse_channels', return_value=work) as parse):
            for route in ('parse', 'info', 'ytdlp'):
                response = self.client.post('/api/' + route, json={'url': article})
                self.assertEqual(response.json(), {'success': True, 'data': post})
                response = self.client.post('/api/' + route, json={'url': 'https://mp.weixin.qq.com/sph/Example_123?si=ignored'})
                self.assertEqual(response.json(), {'success': True, 'data': work})
            resolve.assert_awaited_once_with(article, 'wechat_mp')
            parse.assert_awaited_once_with('Example_123')
        self.assertEqual(self.app.state.grants.source(1, 'media', picture), article)
        self.assertEqual(self.app.state.grants.source(1, 'media', work['url']), channel)

    def test_invalid_shares_and_hosts_do_not_start_any_extractor(self):
        bad_share = 'https://channels.weixin.qq.com/finder-preview/pages/sph?id=a&id=b'
        for route in ('parse', 'info', 'ytdlp', 'download'):
            with patch.object(media, '_parse_url') as parse:
                for url in [bad_share, 'https://weixin.qq.com/sph/id/other', 'https://[broken',
                            'https://name@x.com/artist/status/1234', 'https://example.org/?next=weixin.qq.com']:
                    response = self.client.post('/api/' + route, json={'url':url})
                    self.assertEqual(response.status_code, 400, (route, url))
                    if url == bad_share:
                        self.assertEqual(response.json()['error_code'], 'wechat_invalid_share')
                parse.assert_not_called()

    def test_tiktok_routes_run_the_local_engine_once(self):
        data = dict(source=TIKTOK, url='https://media.example/video.mp4', formats=[])
        for route in ('parse', 'info', 'tkinfo', 'ytdlp'):
            with patch.object(media, '_ytdlp_extract', return_value=data) as local:
                result = self.client.post('/api/' + route, json={'url': TIKTOK, 'refresh': True})
                self.assertEqual(result.json(), {'success': True, 'data': data})
                local.assert_called_once_with(TIKTOK)

    def test_x_post_photos_are_preserved_without_following_embedded_cards(self):
        post = {'id_str': '1234567890', 'text': '我的图集', 'user': {'screen_name':'artist'},
                'entities': {'urls': [{'expanded_url': 'https://example.org/other'}]},
                'extended_entities': {'media': [{'type':'photo','media_url_https':url}
                    for url in (PHOTO, PHOTO, 'https://pbs.twimg.com.example.org/wrong', PHOTO + '?n=2')]}}
        for route in ('parse', 'info', 'ytdlp'):
            with patch('yt_dlp.extractor.twitter.TwitterIE._extract_status', return_value=post) as read:
                result = self.client.post('/api/' + route, json={'url': X + '?tracking=private', 'refresh':True})
                self.assertEqual(result.status_code, 200, result.text)
                read.assert_called_once_with('1234567890')
                self.assertEqual(result.json()['data']['images'], [PHOTO, PHOTO + '?n=2'])
                self.assertEqual(result.json()['data']['source'], X)
                self.assertTrue(self.app.state.grants.allows(1, 'gallery', X))

    def test_x_mp4_variants_and_poster_stay_separate(self):
        low = VIDEO.replace('1280x720','640x360')
        variants = [{'content_type': 'video/mp4', 'url': item} for item in
                    (low, VIDEO, VIDEO, 'https://example.org/a.mp4', 'https://video.twimg.com.user.example/abc')]
        post = {'extended_entities': {'media': [{'type':'video', 'media_url_https':PHOTO,
                'video_info': {'duration_millis': 12789, 'variants':variants}}]}}
        with patch('yt_dlp.extractor.twitter.TwitterIE._extract_status', return_value=post):
            data = asyncio.run(media._parse_url(X))
        self.assertEqual([f['url'] for f in data['formats']], [VIDEO, low])
        self.assertEqual([f['height'] for f in data['formats']], [720, 360])
        self.assertEqual((data['duration'], data['thumbnail'], data['images']), (12.789, PHOTO, []))

    def test_x_does_not_relay_errors_or_retry_another_service(self):
        with patch('yt_dlp.extractor.twitter.TwitterIE._extract_status', side_effect=RuntimeError('HTTP Error 429 secret')) as read:
            result = self.client.post('/api/parse', json={'url': X})
        read.assert_called_once()
        self.assertFalse(result.json()['success'])
        self.assertIn('频率', result.text)
        self.assertNotIn('secret', result.text)

    def test_no_remote_resolver_hosts_in_first_party_runtime(self):
        root = Path(__file__).resolve().parents[1]
        files = [*root.glob('backend/*.py'), *root.glob('backend/materials/*.py'), *root.glob('web/*.html'), *root.glob('web/assets/*.js'),
                 *root.glob('deploy/linux/*.py'), *root.glob('deploy/linux/*.sh')]
        for file in files:
            text = file.read_text().lower()
            for forbidden in ('mtotech.com', 'ynvan.com', 'tikwm.com', 'fxtwitter.com', 'api.bugpk.com',
                              'api.aiys.net', 'x.mxioi.com'):
                self.assertNotIn(forbidden, text, str(file))
