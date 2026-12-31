import json
import unittest
from unittest.mock import patch

from backend import live_api
from backend.live_rooms import RoomUnavailable, douyin_ref, douyin_streams, share_url, prepare_formats


class DouyinLiveTests(unittest.TestCase):
    def test_search_page_and_shares(self):
        for value in ['https://www.douyin.com/search/%E9%A3%8E?type=live&live_web_rid=ab.3',
                      'https://www.douyin.com/root/live/ab.3/?track=1', 'https://live.douyin.com/ab.3']:
            self.assertEqual(share_url(value), 'https://live.douyin.com/ab.3')
        self.assertEqual(share_url('https://www.iesdouyin.com/share/live/123/?x=1'),
                         'https://webcast.amemv.com/douyin/webcast/reflow/123')
        for value in ['https://www.douyin.com/search/text?live_web_rid=555&modal_id=123',
                      'https://douyin.com/search/text?live_web_rid=555&aweme_id=123',
                      'https://douyin.com/search/text?live_web_rid=5&live_web_rid=6',
                      'https://www.douyin.com/search/text?live_web_rid=..',
                      'https://live.douyin.com.example.com/123', 'https://live.douyin.com/live.flv?token=abc']:
            self.assertIsNone(douyin_ref(value))
            self.assertEqual(share_url(value), value)

    def test_sdk_order_metrics_and_signature(self):
        url = 'https://cdn.example/a.flv?token=abc%2B%2F%3D&x=0'
        data = {'hd': {'main': {'flv': url, 'hls': 'https://cdn.example/a.m3u8', 'sdk_params': json.dumps({
            'resolution': '1080x1920', 'fps': 60, 'VCodec': 'bytevc1', 'vbitrate': '3400000'})}},
            'sd': {'main': {'flv': 'https://cdn.example/b.flv', 'sdk_params': {'resolution': '360x640', 'fps': 'NaN'}}},
            'ao': {'main': {'flv': 'https://cdn.example/audio.flv?only_audio=1'}},
            'bad': {'main': {'flv': 'javascript:alert(0)', 'hls': 'http://name@cdn.example/f'}}}
        pull = {'stream_data': json.dumps({'data': data}), 'options': {'qualities': [
            {'name':'蓝光', 'level': 6, 'sdk_key': 'hd'}]}}
        meta = douyin_streams({'status': 2, 'stream_url': {'live_core_sdk_data': {'pull_data': pull},
                                'flv_pull_url': {'HD1': url}}}, {'nickname': '主播'})
        result = live_api._page_result('https://live.douyin.com/123', meta)
        prepare_formats(result, True)
        hls, flv, sd, audio = result['formats']
        self.assertEqual(flv['url'], url)
        self.assertEqual(hls['display_label'], '蓝光')
        self.assertEqual((flv['line'], flv['fps'], flv['height'], flv['bitrate']), ('H.265', 60, 1920, 3400000))
        self.assertGreater(hls['rank'], sd['rank'])
        self.assertEqual(sd['fps'], 0)
        self.assertEqual(audio['display_label'], '仅音频')
        self.assertTrue(all(f['recordable'] for f in result['formats']))
        self.assertEqual(len({f['stream_name'] for f in result['formats']}), 4)

    def test_partial_sdk_record_keeps_other_legacy_qualities(self):
        first, next_stream = 'https://cdn.example/one.flv', 'https://cdn.example/two.flv'
        sdk = {'stream_data': {'data': {'hd': {'main': {'flv': first}}}}}
        streams = {'live_core_sdk_data': {'pull_data': sdk}, 'flv_pull_url': {'HD1': first, 'SD1': next_stream}}
        result = douyin_streams({'status': 2, 'stream_url': streams}, {})
        self.assertEqual([v.url for v in result['variants']], [first, next_stream])

    def test_official_page_and_api_only(self):
        for url in ('https://live.douyin.com/123', 'https://webcast.amemv.com/douyin/webcast/reflow/456'):
            with patch('urllib.request.build_opener') as create, patch.object(live_api, '_streamlink_extract') as sl:
                room = {'status': 2, 'title': '青山', 'stream_url': {'hls_pull_url': 'https://cdn.example/1.m3u8'}}
                values = [json.dumps({'data': {'room': room, 'data':[room]}}).encode()]
                if 'live.douyin' in url:
                    values.insert(0, b'<html>room</html>')
                create.return_value.open.return_value.__enter__.return_value.read.side_effect = values
                result = live_api.resolve_live(url)
                self.assertEqual(result['title'], '青山')
                self.assertEqual(result['source'], url)
                for call in create.return_value.open.call_args_list:
                    self.assertIn(call.args[0].host, {'live.douyin.com', 'webcast.amemv.com'})
                sl.assert_not_called()

    def test_restrictions_and_empty_rooms(self):
        for status, code in ((4, 'offline'), (2, 'restricted')):
            with patch('urllib.request.build_opener') as create, self.assertRaises(RoomUnavailable) as error:
                create.return_value.open.return_value.__enter__.return_value.read.return_value = json.dumps(
                    {'data': {'room': {'status': status}}}).encode()
                live_api.resolve_live('https://webcast.amemv.com/douyin/webcast/reflow/456')
            self.assertEqual(error.exception.code, code)
        with patch('urllib.request.build_opener') as create, self.assertRaises(RoomUnavailable):
            create.return_value.open.return_value.__enter__.return_value.read.return_value = '请完成验证'.encode()
            live_api.resolve_live('https://live.douyin.com/123')
        self.assertEqual(create.return_value.open.call_count, 1)
