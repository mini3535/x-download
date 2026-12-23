from __future__ import annotations

import json
import unittest

from backend.live_rooms import (
    RoomUnavailable, bili_room, douyin_room, kuaishou_room, page_parser, prepare_formats, share_url,
)


def bili_page(status, **init):
    return 'window.__NEPTUNE_IS_MY_WAIFU__=' + json.dumps({
        'roomInitRes': {'data': {'live_status': status, **init}},
        'roomInfoRes': {'data': {'room_info': {'title': 'Live'}, 'anchor_info': {'base_info': {'uname': 'Host'}}}},
    }) + ';</script>'


def douyin_page(status, **room):
    info = {'room': {'status': status, **room}}
    state = {'state': {'roomStore': {'roomInfo': info}}}
    return 'self.__pace_f.push(' + json.dumps([1, '1:' + json.dumps([None, state])]) + ');'


def ks_page(item):
    return 'window.__INITIAL_STATE__=' + json.dumps({'liveroom': {'playList': [item]}}) + ';'


class RoomTests(unittest.TestCase):
    def test_mobile_share_and_canonical_rooms(self):
        for value, url in [
            ('分享： https://m.live.bilibili.com/h5/123/?from=app 进来看！', 'https://live.bilibili.com/123'),
            ('https://live.bilibili.com/blanc/66?from=web', 'https://live.bilibili.com/66'),
            ('（https://live.douyin.com/9288?source=share）。', 'https://live.douyin.com/9288'),
            ('https://m.huya.com/huya123?x=1', 'https://www.huya.com/huya123'),
            ('https://m.douyu.com/1234', 'https://www.douyu.com/1234'),
            ('https://m.twitch.tv/foo_bar', 'https://www.twitch.tv/foo_bar'),
        ]:
            with self.subTest(value=value):
                self.assertEqual(share_url(value), url)
        stream = 'https://media.example/playlist.m3u8?x=a%26b&part=2,3&label=show(HD)'
        self.assertEqual(share_url(stream), stream)
        self.assertIsNone(page_parser('https://live.bilibili.com.example/6'))
        for value in (None, {}, 'file:///tmp/demo', 'abc', 'https://a.example https://b.example', 'http://[abc'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                share_url(value)

    def test_bili_states_and_incomplete_pages(self):
        for status, code in [(0, 'offline'), (2, 'replay')]:
            with self.assertRaises(RoomUnavailable) as err:
                bili_room(bili_page(status))
            self.assertEqual(err.exception.code, code)
        with self.assertRaises(RoomUnavailable) as err:
            bili_room(bili_page(1, encrypted=True, pwd_verified=False))
        self.assertEqual(err.exception.code, 'restricted')
        self.assertEqual(bili_room('invalid page'), {})

    def test_bili_only_offered_quality_and_cdn_lines(self):
        codec = {'current_qn': 250, 'accept_qn': [10000, 250], 'codec_name': 'avc', 'base_url': '/live.m3u8?',
                 'url_info': [{'host': 'https://a.example', 'extra': 'a=1'}, {'host': 'https://b.example'}]}
        play = {'g_qn_desc': [{'qn': 250, 'desc': '超清'}, {'qn': 10000, 'desc': '原画'}],
                'stream': [{'format': [{'format_name': 'ts', 'codec': [codec]}]}]}
        data = bili_room(bili_page(1, playurl_info={'playurl': play}))
        self.assertEqual((data['title'], data['uploader']), ('Live', 'Host'))
        self.assertEqual([v.quality for v in data['variants']], ['超清', '超清'])
        self.assertEqual(data['variants'][0].url, 'https://a.example/live.m3u8?a=1')
        self.assertEqual(data['variants'][1].line, 'H.264')

    def test_douyin_live_and_ended(self):
        page = douyin_page(2, title='房间', owner={'nickname': '主播'}, stream_url={
            'hls_pull_url_map': {'FULL_HD1': 'https://a.example/1.m3u8'},
            'flv_pull_url': {'FULL_HD1': 'https://a.example/1.flv'},
        })
        data = douyin_room('self.__pace_f.push( invalid roomStore roomInfo' + page)
        self.assertEqual(data['uploader'], '主播')
        self.assertEqual([(x.protocol, x.quality) for x in data['variants']], [('hls', 'full_hd1'), ('flv', 'full_hd1')])
        with self.assertRaisesRegex(RoomUnavailable, '已结束'):
            douyin_room(douyin_page(4))
        self.assertEqual(douyin_room(douyin_page(0)), {})

    def test_kuaishou_live_codecs_and_hidden_renditions(self):
        tracks = [{'name': '超清', 'url': 'https://a.example/live.flv?from=web', 'bitrate': 2000},
                  {'name': '隐藏', 'url': 'https://a.example/hidden.flv', 'hidden': True}]
        play = {'adaptationSet': {'representation': tracks}}
        for value in ([play], play, {'h264': play, 'hevc': {}}):
            with self.subTest(play=value):
                page = ks_page({'isLiving': True, 'liveStream': {'playUrls': value, 'hlsPlayUrl': 'https://a.example/a.m3u8'},
                                'author': {'name': 'name:undefined,'}, 'unrelated': None})
                data = kuaishou_room(page.replace('null', 'undefined'))
                self.assertEqual(data['uploader'], 'name:undefined,')
                self.assertEqual([(v.quality, v.protocol) for v in data['variants']], [('超清', 'flv')])
        fallback = kuaishou_room(ks_page({'liveStream': {'hlsPlayUrl': 'https://a.example/a.m3u8'}}))
        self.assertEqual(fallback['variants'][0].protocol, 'hls')

    def test_kuaishou_reasons(self):
        for entry, code in [({'isLiving': False}, 'offline'), ({'errorType': {'title': '请求过快'}}, 'busy'),
                            ({'liveStream': {'privateLive': True}}, 'restricted')]:
            with self.assertRaises(RoomUnavailable) as err:
                kuaishou_room(ks_page(entry))
            self.assertEqual(err.exception.code, code)

    def test_quality_groups_keep_distinct_line_names_and_track_types(self):
        streams = [('al_2000k', 'one'), ('hs_2000k', 'two'), ('al_source', 'three'), ('best', 'three')]
        formats = [{'engine': 'streamlink', 'format_id': name, 'stream_name': name,
                    'url': 'https://media.example/' + target + '.flv'} for name, target in streams]
        formats += [{'engine': 'yt-dlp', 'format_id': 'audio', 'vcodec': 'none', 'protocol': 'm3u8_native',
                     'url': 'https://media.example/audio'},
                    {'engine': 'yt-dlp', 'format_id': 'video', 'acodec': 'none', 'protocol': 'https'}]
        prepare_formats({'formats': formats, 'platform': '虎牙'}, True)
        self.assertEqual([f['display_label'] for f in formats[:3]], ['2 Mbps', '2 Mbps', '原画'])
        self.assertEqual([f['line'] for f in formats[:2]], ['AL', 'HS'])
        self.assertTrue(formats[2]['recommended'])
        self.assertGreater(formats[2]['rank'], formats[0]['rank'])
        self.assertIn('仅音频', formats[4]['display_label'])
        self.assertTrue(formats[4]['recordable'])
        self.assertIn('无声', formats[5]['display_label'])
        self.assertFalse(formats[5]['recordable'])
