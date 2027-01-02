"""Video choices and defaults, with no platform requests or personal settings."""
import asyncio
import io
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from backend import media_api as media


SOURCE = 'https://www.douyin.com/video/1234567890123456789'
HD = 'https://example.org/hd.mp4'
SD = 'https://example.org/sd.mp4'
WM = 'https://example.org/download.mp4'


def address(url, width, height):
    return {'url_list': [url], 'width': width, 'height': height}


class QualityTests(unittest.TestCase):
    def test_bilibili_selected_part_survives_parse_and_download_source(self):
        calls = []
        def response(request, **kwargs):
            query = parse_qs(urlsplit(request.full_url).query)
            calls.append(query)
            data = ({'cid': 10, 'title': '课程', 'bvid': 'BV1234', 'duration': 30,
                     'pages': [{'page': 1, 'cid': 10, 'part': '第一课', 'duration': 10},
                               {'page': 2, 'cid': 20, 'part': '第二课', 'duration': 20}]}
                    if len(calls) == 1 else {'dash': {'video': [{'id': 80, 'baseUrl': HD}],
                                                     'audio': [{'baseUrl': SD}]}})
            return io.BytesIO(json.dumps({'code': 0, 'data': data}).encode())
        with (patch.object(media.urllib.request, 'urlopen', side_effect=response),
              patch.object(media, 'cookie_header_for_url', return_value='')):
            data = media._bilibili_extract('https://www.bilibili.com/video/BV1234/?p=2')
        self.assertEqual(calls[1]['cid'], ['20'])
        self.assertEqual(parse_qs(urlsplit(data['source']).query), {'p': ['2']})
        self.assertEqual(data['duration'], 20)
        self.assertIn('第二课', data['title'])

    def test_bilibili_silent_dash_is_a_valid_video(self):
        replies = [{'cid': 10}, {'dash': {'video': [{'id': 80, 'baseUrl': HD}], 'audio': []}}]
        with (patch.object(media.urllib.request, 'urlopen', side_effect=[
                io.BytesIO(json.dumps({'code': 0, 'data': data}).encode()) for data in replies]),
              patch.object(media, 'cookie_header_for_url', return_value='')):
            data = media._bilibili_extract('https://www.bilibili.com/video/BV1234')
        self.assertEqual(data['url'], HD)
        self.assertFalse(data['formats'][0]['merge_audio'])

    def test_bilibili_muxed_response_uses_the_local_engine(self):
        replies = [{'cid': 10}, {'durl': [{'url': HD}]}]
        expected = {'source': SOURCE, 'url': HD}
        with (patch.object(media.urllib.request, 'urlopen', side_effect=[
                io.BytesIO(json.dumps({'code': 0, 'data': data}).encode()) for data in replies]),
              patch.object(media, 'cookie_header_for_url', return_value=''),
              patch.object(media, '_ytdlp_extract', return_value=expected) as fallback):
            result = media._bilibili_extract('https://www.bilibili.com/video/BV1234')
        self.assertEqual(result, expected)
        fallback.assert_called_once_with('https://www.bilibili.com/video/BV1234')

    def test_single_video_with_playlist_context_does_not_extract_the_playlist(self):
        with patch.object(media.engines.yt_dlp.load(), 'YoutubeDL') as factory:
            factory.return_value.__enter__.return_value.extract_info.return_value = {
                'url': HD, 'format_id': 'http', 'vcodec': 'h264', 'acodec': 'aac'}
            media._ytdlp_extract('https://www.youtube.com/watch?v=TestClip_01&list=PLexample')
        self.assertTrue(factory.call_args.args[0].get('noplaylist'))
        self.assertEqual(factory.call_args.args[0].get('playlistend'), 1)

    def test_post_returned_as_a_playlist_keeps_the_downloaders_first_entry(self):
        with patch.object(media.engines.yt_dlp.load().YoutubeDL, 'extract_info', return_value={
                '_type': 'playlist', 'entries': [{'title': 'first', 'url': HD, 'format_id': 'http',
                                                  'vcodec': 'h264', 'acodec': 'aac'},
                                                 {'title': 'second', 'url': SD}]}):
            result = media._ytdlp_extract('https://example.org/post')
        self.assertEqual((result['title'], result['url']), ('first', HD))

    def test_bilibili_codecs_keep_stable_selectors_when_manifest_order_changes(self):
        rows = [
            {'id': 80, 'width': 1920, 'height': 1080, 'baseUrl': HD, 'codecs': 'avc1.640028',
             'bandwidth': 2100000, 'frameRate': '30000/1001'},
            {'id': 80, 'width': 1920, 'height': 1080, 'baseUrl': WM, 'codecs': 'hev1.1.6.L120',
             'bandwidth': 1600000, 'frameRate': '30000/1001'},
            {'id': 64, 'width': 1280, 'height': 720, 'baseUrl': SD, 'codecs': 'avc1.4d', 'bandwidth': 900000},
        ]

        def parse(tracks):
            def response(data):
                return io.BytesIO(json.dumps({'code': 0, 'data': data}).encode())
            dash = {'video': tracks, 'audio': [{'baseUrl': 'https://example.org/audio.m4a'}]}
            with (patch.object(media.urllib.request, 'urlopen', side_effect=[response({'cid': 10}), response({'dash': dash})]),
                  patch.object(media, 'cookie_header_for_url', return_value='')):
                return media._bilibili_extract('https://www.bilibili.com/video/BV1234')

        first = parse(rows)
        self.assertEqual(first['url'], HD)
        self.assertEqual([row['url'] for row in first['formats']], [HD, WM, SD])
        self.assertEqual(len({row['format_id'] for row in first['formats']}), 3)
        self.assertEqual(first['formats'], parse(rows[::-1])['formats'])

    def parse(self, video, alternate=None, **extra):
        with (patch.object(media, 'fetch_douyin_detail', return_value={'video': video, **extra}),
              patch.object(media, 'load_cookies', return_value={}),
              patch.object(media, '_ytdlp_extract', return_value=alternate or {}) as secondary):
            if isinstance(alternate, Exception):
                secondary.side_effect = alternate
            result = asyncio.run(media._douk_parse(SOURCE))
        return result, secondary

    def test_portrait_bitrate_and_direct_variants_keep_details_and_unique_ids(self):
        video = {'duration': '10000', 'play_addr': address(SD, 720, 1280),
                 'play_addr_h264': address(SD, 720, 1280),
                 'play_addr_bytevc1': address('https://example.org/hevc.mp4', 720, 1280),
                 'bit_rate': [
                     {'gear_name': 'high', 'FPS': '30', 'bit_rate': '1600000', 'play_addr': address(SD, 720, 1280)},
                     {'gear_name': 'high', 'fps': 60, 'data_size': '7000000', 'play_addr': address(HD, '1080', '1920')},
                 ]}
        data, secondary = self.parse(video)
        secondary.assert_not_called()
        self.assertEqual(data['url'], HD)
        self.assertEqual(len(data['formats']), 3)
        self.assertEqual(len({f['format_id'] for f in data['formats']}), 3)
        self.assertEqual(data['formats'][0]['filesize'], 7000000)
        sd = next(f for f in data['formats'] if f['url'] == SD)
        self.assertEqual((sd['fps'], sd['filesize_approx']), (30, 2000000))
        self.assertIn('h265', [f['vcodec'] for f in data['formats']])

    def test_watermarked_copy_does_not_block_lookup_or_become_default(self):
        video = {'play_addr': address(SD, 1280, 720), 'download_addr': address(WM, 3840, 2160)}
        high = {'url': HD, 'width': 1920, 'height': 1080, 'http_headers': {'Referer': SOURCE}}
        alternate = {'url': SD, 'formats': [high, high, {'url': SD}, {'url': 'https://example.org/a', 'vcodec': 'none'}]}
        data, secondary = self.parse(video, alternate)
        secondary.assert_called_once()
        self.assertEqual([f['url'] for f in data['formats']], [HD, SD, WM])
        self.assertEqual((data['url'], data['fallbackUrl'], data['http_headers']), (HD, HD, high['http_headers']))
        self.assertTrue(data['formats'][-1]['watermarked'])

    def test_lower_alternate_cannot_replace_the_highest_choice(self):
        data, _ = self.parse({'play_addr': address(HD, 1920, 1080)},
                             {'url': SD, 'formats': [{'url': SD, 'width': 1280, 'height': 720}]})
        self.assertEqual(data['url'], HD)
        self.assertEqual(len(data['formats']), 2)

    def test_failed_supplement_preserves_video(self):
        for error in (TimeoutError(), RuntimeError('offline')):
            data, _ = self.parse({'play_addr': HD}, error)
            self.assertEqual(data['url'], HD)
            self.assertEqual(len(data['formats']), 1)

    def test_gallery_is_never_supplemented(self):
        data, secondary = self.parse({}, images=[{'url_list': [SD]}])
        secondary.assert_not_called()
        self.assertEqual(data['type'], 'image')
        self.assertEqual(data['images'], [SD])

    def test_missing_variant_dimensions_do_not_inherit_full_resolution(self):
        data, _ = self.parse({'width': 1920, 'height': 1080, 'play_addr': HD,
                              'bit_rate': {'gear_name': 'adapt_540_1', 'play_addr': {'url_list': [SD]}}})
        sd = next(f for f in data['formats'] if f['url'] == SD)
        self.assertFalse(sd['height'])
        self.assertEqual(data['url'], HD)
