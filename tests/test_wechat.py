from __future__ import annotations

import asyncio
import json
import os
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import live_api, media_api, wechat
from backend.sharing import MediaGrants, shared

SHORT = "https://weixin.qq.com/sph/Example_123"
LONG = "https://channels.weixin.qq.com/finder-preview/pages/sph?id=Example_123"
AVC = "https://finder.video.qq.com/standard.mp4"
HEVC = "https://example.finder.video.qq.com/small.mp4"
MP = SHORT.replace('weixin.', 'mp.weixin.')


def atom(name, data, *, large=False):
    size = len(data) + (16 if large else 8)
    if large:
        return (1).to_bytes(4, "big") + name + size.to_bytes(8, "big") + data
    return size.to_bytes(4, "big") + name + data


def movie_header(version=0, scale=1000, ticks=15103):
    width = 4 if version == 0 else 8
    data = bytes([version]) + bytes(3 + 2 * width) + scale.to_bytes(4, "big") + ticks.to_bytes(width, "big")
    return atom(b"mvhd", data + bytes(80))


def video_prefix(codec, duration=15103):
    track = atom(b'tkhd', bytes(76) + (576 << 16).to_bytes(4, 'big') + (1024 << 16).to_bytes(4, 'big'))
    entry = atom(b'stsd', bytes(7) + b'\1' + atom(codec, bytes(78)))
    return atom(b'ftyp', b'isom' + b'avc1') + atom(b'moov', movie_header(ticks=duration) +
           atom(b'trak', track + atom(b'mdia', atom(b'minf', atom(b'stbl', entry)))))


class ShareTests(unittest.TestCase):
    def test_duration_reads_both_movie_versions_from_a_bounded_prefix(self):
        ftyp = atom(b"ftyp", b"isom")
        for version in (0, 1):
            moov = atom(b"moov", atom(b"free", b"") + movie_header(version) + bytes(40000), large=bool(version))
            self.assertAlmostEqual(wechat._movie_duration(bytearray((ftyp + moov)[:32768])), 15.103)
        ticks = 2**32 + 1234
        self.assertEqual(wechat._movie_duration(atom(b"moov", movie_header(1, 90000, ticks))), ticks / 90000)

    def test_duration_ignores_truncated_invalid_and_unset_values(self):
        for invalid in (b"", movie_header(), movie_header()[:-1], atom(b"mdat", movie_header()),
                        atom(b"moov", movie_header())[:-1], b"\x00\x00\x00\x01moov",
                        b"\x00\x00\x00\x02moov" + movie_header(), atom(b"moov", atom(b"mvhd", b"\0")),
                        *(atom(b"moov", header) for header in (movie_header(2), movie_header(scale=0),
                          movie_header(ticks=0), movie_header(ticks=2**32-1), movie_header(1, ticks=2**64-1)))):
            self.assertIsNone(wechat._movie_duration(invalid))

    def test_mp4_display_size_requires_a_complete_nonempty_track(self):
        def header(version, width, height):
            length = 104 if version else 92
            return (length.to_bytes(4, "big") + b"tkhd" + bytes([version]) + bytes(length - 17)
                    + (width << 16).to_bytes(4, "big") + (height << 16).to_bytes(4, "big"))

        for version in (0, 1):
            video = header(version, 576, 768)
            data = atom(b'free', b'isom') + header(0, 0, 0) + video
            self.assertEqual(wechat._track_size(data), {"width": 576, "height": 768})
            for invalid in (data[:-1], video[4:], header(2, 123, 456), header(version, 0, 480),
                            atom(b'free', video), atom(b'mdat', video)):
                self.assertEqual(wechat._track_size(invalid), {})

    def test_codec_and_dimensions_must_belong_to_the_same_track(self):
        header = atom(b'tkhd', bytes(76) + (720 << 16).to_bytes(4, 'big') + (1280 << 16).to_bytes(4, 'big'))
        for length in (0, 77, 78):
            stsd = atom(b'stsd', bytes(7) + b'\1' + atom(b'avc1', bytes(length)))
            stream = atom(b'mdia', atom(b'minf', atom(b'stbl', stsd)))
            for tracks in [atom(b'trak', header) + atom(b'trak', stream),
                           atom(b'trak', atom(b'free', header) + stream),
                           atom(b'trak', header + atom(b'free', stream))]:
                self.assertEqual(wechat._video_track(atom(b'moov', tracks)), ({}, ''))
            info = wechat._video_track(atom(b'moov', atom(b'trak', header + stream)))
            self.assertEqual(info, ({'width': 720, 'height': 1280}, 'h264') if length == 78 else ({}, ''))

    def test_canonical_id(self):
        for url in [SHORT, SHORT + "/?tracking=1#text", LONG, LONG + "&from=user", MP, MP + '?share=1']:
            self.assertEqual(wechat.channels_share_id(url), "Example_123")

    def test_ambiguous_or_unrelated_links_are_not_forwarded(self):
        for url in [
            SHORT.replace(".com", ".com.example"), SHORT.replace("//", "//user@"),
            SHORT.replace(".com", ".com:80"), SHORT + "/other", SHORT + "%2Fother",
            LONG + "&id=duplicate", LONG + "&id=", SHORT + "x" * 129, SHORT + " ",
            MP.replace('mp.', 'fake.'), MP + '\\other', LONG + '&%69d=other', SHORT + '?' + 'a' * 8192,
        ]:
            with self.subTest(url=url):
                self.assertEqual(wechat.channels_share_id(url), "")


class ParserTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.state.grants = MediaGrants()
        self.app = app
        self.owner = 1

        @app.middleware('http')
        async def fixture_member(request, call_next):
            if shared():
                request.state.member_id = self.owner
            return await call_next(request)

        app.include_router(media_api.router)
        app.include_router(live_api.router)
        self.client = self.enterContext(TestClient(app))
        self.enterContext(patch.dict(os.environ, XDOWNLOAD_WECHAT_PUBLIC="1"))
        self.enterContext(patch.object(media_api, "_cache", {}))
        self.requests = []
        self.feed = {"description": "公开作品", "likeCountFmt": "256"}
        self.page = ''
        self.override = {}
        client = httpx.AsyncClient
        transport = httpx.MockTransport(self.respond)
        self.enterContext(patch.object(httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw)))

    def respond(self, request):
        self.requests.append(request)
        if str(request.url) in self.override:
            return self.override[str(request.url)]()
        if str(request.url) == LONG:
            return httpx.Response(200, html=self.page, headers={"Set-Cookie": "preview=sample"})
        if request.url.path.endswith("get_feed_info"):
            return httpx.Response(200, json={"data": {
                "feedInfo": self.feed, "authorInfo": {"nickname": "作者"},
            }})
        if str(request.url) in (AVC, HEVC):
            codec = b"avc1" if str(request.url) == AVC else b"hvc1"
            content = video_prefix(codec).ljust(32768, bytes(1))
            return httpx.Response(206, content=content, headers={'Content-Type': 'video/mp4',
                                  'Content-Range': 'bytes 0-32767/98765'})
        if request.url.path == "/expired":
            return httpx.Response(200, text="expired")
        self.fail(f"Unexpected request to {request.url.host}")

    def parse(self, url=SHORT, **kwargs):
        return self.client.post("/api/parse", json={"url": url, **kwargs})

    def use_site_policy(self, flag="0", ask="1"):
        self.enterContext(patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='1',
                                     XDOWNLOAD_WECHAT_PUBLIC=flag, XDOWNLOAD_WECHAT_ASK=ask))
        return self.client.get("/api/health").json()

    def test_legacy_flags_and_endpoints_never_forward_anything(self):
        self.feed['coverUrl'] = 'https://example.qpic.cn/cover'
        old = dict(wechat_public=True, wechat_mto=True, wechat_offer='stale', youtube_public=True)
        for flag, ask in [('1', '0'), ('yes', '1'), ('0', '1'), ('0', '0')]:
            health = self.use_site_policy(flag, ask)
            self.assertEqual((health['resolver_mode'], health['wechat_mode']), ('local', 'official'))
            self.assertFalse(health['wechat_public'])
            self.assertIsNone(health['wechat_provider'])
            for path in ('/api/info', '/api/parse', '/api/download', '/api/ytdlp'):
                self.requests.clear()
                response = self.client.post(path, json=dict(url=MP + '?tracking=hidden#text', **old))
                self.assertEqual(response.status_code, 422, path)
                reply = response.json()
                self.assertFalse(reply['success'])
                self.assertEqual(reply['error_code'], 'wechat_no_video')
                self.assertIn('封面', reply['error'])
                self.assertNotIn('hidden', response.text)
                self.assertNotIn('wechat_offer', reply)
                self.assertNotIn('can_retry_mto', reply)
                self.assertEqual(reply['data']['formats'], [])
                self.assertEqual(reply['data']['images'], [])
                self.assertEqual(reply['data']['url'], '')
                self.assertEqual(reply['data']['source'], SHORT)
                self.assertEqual(reply['data']['thumbnail'], self.feed['coverUrl'])
                self.assertEqual(reply['preview_url'], LONG)
                self.assertFalse(media_api._cache)
                page, api = self.requests
                self.assertEqual(str(page.url), LONG)
                self.assertEqual((api.method, api.url.host), ('POST', 'channels.weixin.qq.com'))
                self.assertEqual(json.loads(api.content)['shortUri'], 'Example_123')
                self.assertNotIn(b'hidden', api.content)

    def test_source_launch_is_also_official_only(self):
        for flag in ['0', '1', 'on']:
            with patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='0', XDOWNLOAD_WECHAT_PUBLIC=flag):
                reply = self.parse(wechat_public=True).json()
                self.assertEqual(reply['error_code'], 'wechat_no_video')
                self.assertEqual(reply['data']['wechat_resolver'], 'official')
        self.assertEqual([r.url.host for r in self.requests], ['channels.weixin.qq.com'] * 6)

    def test_official_variants_expose_real_size_and_keep_page_cookies_off_cdn(self):
        self.use_site_policy('1')
        self.feed.update(description='第一行\n完整文案', videoUrl=AVC, h264VideoInfo={'videoUrl': AVC},
                         h265VideoInfo={'videoUrl': HEVC})
        result = self.parse(LONG + '&tracking=hidden').json()['data']
        self.assertEqual((result['wechat_resolver'], result['url'], result['source']), ('official', AVC, SHORT))
        self.assertEqual((result['title'], result['desc']), ('第一行', self.feed['description']))
        self.assertEqual([f['quality'] for f in result['formats']], ['H.264', 'H.265'])
        for item in result['formats']:
            self.assertEqual((item['width'], item['height'], item['duration'], item['filesize']), (576, 1024, 15.103, 98765))
            self.assertTrue(self.app.state.grants.allows(1, 'media', item['url']))
        self.assertEqual(len(self.requests), 4)
        for req in self.requests[-2:]:
            self.assertTrue({'cookie', 'authorization', 'origin', 'x-forwarded-for'}.isdisjoint(req.headers))
            self.assertEqual(req.headers['accept-encoding'], 'identity')
            self.assertEqual(req.headers['referer'], 'https://channels.weixin.qq.com/')
            self.assertEqual(req.headers['range'], 'bytes=0-32767')
        self.assertEqual(self.parse(MP).json()['data'], result)
        self.assertEqual(len(self.requests), 4)
        self.assertTrue(self.parse(refresh=True).json()['success'])
        self.assertEqual(len(self.requests), 8)

    def test_public_page_video_sources(self):
        self.use_site_policy()
        for html, expected in [
            (f'<meta property="og:video:secure_url" content="{AVC}">', [AVC]),
            (f'<meta name="og:video:url" content="{AVC}"><meta property="og:video" content="{HEVC}">', [AVC, HEVC]),
            (f'<video src="{HEVC}"></video>', [HEVC]),
            (f'<video><source src="{AVC}"/><source src="{HEVC}"></video>', [AVC, HEVC]),
            (f'<meta property="og:url" content="{SHORT}"><meta property="og:video" content="{AVC}">', [AVC]),
        ]:
            self.page = html
            self.assertEqual([f['url'] for f in self.parse(refresh=True).json()['data']['formats']], expected)

    def test_ambiguous_page_untrusted_hosts_tracking_and_posters_are_not_video(self):
        self.use_site_policy()
        for html in [f'<meta property="og:image" content="{AVC}">', f'<script>var url="{AVC}"</script>',
                     f'<video poster="{AVC}"></video>', f'<source src="{HEVC}">',
                     f'<video src="{AVC}"></video><video src="{HEVC}"></video>',
                     f'<meta property="og:url" content="{SHORT}other"><video src="{AVC}"></video>',
                     '<video src="https://example.org/bad.mp4"></video>',
                     f'<video src="{AVC}"></video>' + 'x' * (512 * 1024)]:
            self.page = html
            self.assertEqual(self.parse().json()['error_code'], 'wechat_no_video')
        self.assertTrue(all(r.url.host == 'channels.weixin.qq.com' for r in self.requests))

    def test_restricted_feed_blocks_page_video(self):
        self.use_site_policy()
        self.page = f'<video src="{AVC}"></video>'
        api = 'https://channels.weixin.qq.com/finder-preview/api/feed/get_feed_info'
        for status, code in [(401, 'restricted'), (403, 'restricted'), (429, 'limited'),
                             (302, 'restricted'), (500, 'official_network')]:
            self.override[api] = lambda: httpx.Response(status, headers={'Location': AVC})
            self.assertEqual(self.parse().json()['error_code'], 'wechat_' + code)
        self.override[api] = lambda: httpx.Response(200, json={'data': {'errMsg': {'type': 2}, 'feedInfo': self.feed}})
        self.assertEqual(self.parse().json()['error_code'], 'wechat_restricted')
        self.assertTrue(all(r.url.host == 'channels.weixin.qq.com' for r in self.requests))

    def test_gallery_requires_actual_photo_entries(self):
        self.use_site_policy()
        cover, photo = 'https://example.qpic.cn/cover', 'https://example.qpic.cn/photo'
        self.feed.update(coverUrl=cover, picInfo=[{'url': cover}, None, {'url': 'https://bad.example/other'}])
        self.assertEqual(self.parse().json()['error_code'], 'wechat_no_video')
        self.assertFalse(self.app.state.grants.allows(1, 'gallery', SHORT))
        self.feed['picInfo'] += [{'url': photo}, {'url': photo}]
        self.page = f'<video src="{AVC}"></video>'
        data = self.parse().json()['data']
        self.assertEqual((data['type'], data['images'], data['formats']), ('image', [photo], []))
        self.assertTrue(self.app.state.grants.allows(1, 'gallery', SHORT))
        self.assertFalse(self.app.state.grants.allows(1, 'media', cover))
        self.assertTrue(all(r.url.host == 'channels.weixin.qq.com' for r in self.requests))

    def test_platform_restrictions_prevent_forwarding_and_discard_media(self):
        self.assertEqual(self.use_site_policy(flag="1")["wechat_mode"], "official")
        for example, code in [({"errMsg": {"type": 2}, "feedInfo": {"videoUrl": AVC}}, "restricted"),
                              ({"errMsg": {"type": "2"}}, "restricted"), ({}, "official_reply")]:
            with patch.object(wechat, "_official_feed", return_value=example):
                reply = self.parse(wechat_public=True).json()
                self.assertEqual(reply["error_code"], "wechat_" + code)
                self.assertNotIn("can_retry_public", reply)
        for status, code in [(403, "restricted"), (429, "limited")]:
            failure = httpx.HTTPStatusError("redacted", request=httpx.Request("GET", LONG),
                                           response=httpx.Response(status))
            with patch.object(wechat, "_official_feed", side_effect=failure):
                self.assertEqual(self.parse().json()["error_code"], "wechat_" + code)
        self.assertEqual(self.requests, [])

    def test_missing_identity_network_failure_and_expired_official_video_stay_local(self):
        self.use_site_policy()
        with patch.object(wechat, '_official_feed', side_effect=httpx.ReadTimeout('hidden')):
            reply = self.parse().json()
            self.assertEqual(reply['error_code'], 'wechat_official_network')
            self.assertIn('x diagnose', reply['error'])
            self.assertNotIn('hidden', reply['error'])
            self.assertNotIn('wechat_offer', reply)
        for feed in ({'feedInfo': self.feed}, {'feedInfo': {'description': ['bad']}, 'authorInfo': {'nickname': '作者'}},
                     {'feedInfo': {'description': ' '}, 'authorInfo': {'nickname': '作者'}}):
            with patch.object(wechat, '_official_feed', return_value=feed):
                reply = self.parse().json()
                self.assertNotIn('wechat_offer', reply)
                self.assertEqual(reply['error_code'], 'wechat_no_video')
        self.feed['videoUrl'] = 'https://finder.video.qq.com/expired'
        reply = self.parse().json()
        self.assertEqual(reply['error_code'], 'wechat_media')
        self.assertNotIn('wechat_offer', reply)
        self.assertTrue(all(r.url.host in ('channels.weixin.qq.com', 'finder.video.qq.com') for r in self.requests))

    def test_untrusted_cdn_urls_are_never_probed(self):
        self.use_site_policy()
        for bad in ['https://finder.video.qq.com.unrelated.example/x', 'https://user@finder.video.qq.com/file',
                    AVC.replace('.com/', '.com:8443/'), AVC + '\\other', AVC + 'x' * 8192, {'url': AVC},
                    'https://example.qpic.cn/poster', 'https://127.0.0.1/a.mp4', 'https://finder.video.qq.com@bad.test']:
            self.feed['videoUrl'] = bad
            self.assertEqual(self.parse().json()['error_code'], 'wechat_media')
        self.assertTrue(all(r.url.host == 'channels.weixin.qq.com' for r in self.requests))
        self.assertFalse(media_api._cache)

    def test_reject_expired_partial_and_non_video_files(self):
        self.use_site_policy()
        self.feed['videoUrl'] = AVC
        mp4 = video_prefix(b'avc1')
        headers = {'Content-Type': 'video/mp4'}
        for status, raw, more in [(200, b'not mp4', {}), (200, atom(b'ftyp', b'avc1'), {}),
                                  (200, mp4, {'Content-Type': 'text/html'}), (200, mp4, {'Content-Length': '999999'}),
                                  (206, mp4, {'Content-Range': 'bytes 1-200/201'}), (206, mp4, {}),
                                  (200, video_prefix(b'junk'), {}), (302, mp4, {'Location': HEVC}), (403, mp4, {})]:
            self.override[AVC] = lambda: httpx.Response(status, content=raw, headers={**headers, **more})
            self.assertEqual(self.parse().json()['error_code'], 'wechat_media')
            self.assertFalse(self.app.state.grants.allows(1, 'media', AVC))

    def test_end_of_file_movie_metadata_uses_only_two_bounded_ranges(self):
        self.use_site_policy()
        self.feed['videoUrl'] = HEVC
        ftyp = atom(b'ftyp', b'isom' + b'avc1')
        moov = video_prefix(b'hev1')[len(ftyp):]
        for size, large in [(32720, False), (90000, True)]:
            # The first file splits moov across the first range boundary. In the
            # second, a large mdat precedes moov, with more than 32 KiB at the tail.
            payload = ftyp + atom(b'mdat', bytes(size), large=large)
            tail = moov + (atom(b'free', bytes(64000)) if large else b'')
            file = payload + tail
            offset = len(payload)
            ranges = []

            def reply():
                start = offset if ranges else 0
                part = file[start:start + 32768]
                end = start + len(part) - 1
                ranges.append(self.requests[-1].headers['Range'])
                return httpx.Response(206, content=part, headers={'Content-Type': 'application/octet-stream',
                                      'Content-Range': f'bytes {start}-{end}/{len(file)}'})

            self.override[HEVC] = reply
            item, = self.parse(refresh=True).json()['data']['formats']
            self.assertEqual((item['vcodec'], item['duration'], item['filesize']), ('h265', 15.103, len(file)))
            self.assertEqual(ranges, ['bytes=0-32767', f'bytes={offset}-{min(offset + 32768, len(file)) - 1}'])

    def test_valid_large_movie_metadata_is_not_rejected_at_32_kib(self):
        self.use_site_policy()
        self.feed['videoUrl'] = AVC
        ftyp = atom(b'ftyp', b'isom' + b'avc1')
        original = video_prefix(b'avc1')[len(ftyp):]
        # Padding is legal inside moov. Real files can also have large audio or
        # sample tables before the video track; 32 KiB is not a format limit.
        for padding, at_tail, status in [(48000, False, 206), (48000, False, 200), (400000, True, 206)]:
            with self.subTest(padding=padding, at_tail=at_tail, status=status):
                moov = atom(b'moov', atom(b'free', bytes(padding)) + original[8:])
                file = ftyp + (atom(b'mdat', bytes(65000)) if at_tail else b'') + moov
                ranges = []

                def reply():
                    start, end = map(int, self.requests[-1].headers['Range'][6:].split('-'))
                    end = min(end, len(file) - 1)
                    ranges.append((start, end))
                    return httpx.Response(status, content=file[start:end + 1] if status == 206 else file, headers={
                        'Content-Type': 'video/mp4', 'Content-Range': f'bytes {start}-{end}/{len(file)}'})

                self.override[AVC] = reply
                response = self.parse(refresh=True)
                self.assertEqual(response.status_code, 200, response.text)
                item, = response.json()['data']['formats']
                self.assertEqual((item['vcodec'], item['width'], item['height']), ('h264', 576, 1024))
                self.assertAlmostEqual(item['duration'], 15.103)
                self.assertLessEqual(len(ranges), 3)
                self.assertLessEqual(sum(end - start + 1 for start, end in ranges), 576 * 1024)

    def test_invalid_large_movie_metadata_never_triggers_an_unbounded_read(self):
        self.use_site_policy()
        self.feed['videoUrl'] = AVC
        ftyp = atom(b'ftyp', b'isom' + b'avc1')
        for declared, total in [(600000, 700000), (500000, 490000), (0xffffffff, 700000)]:
            with self.subTest(declared=declared, total=total):
                # The video metadata is outside the first sample. Its declared
                # end must fit both the probe budget and the CDN file size.
                prefix = ftyp + declared.to_bytes(4, 'big') + b'moov' + atom(b'free', bytes(40000))
                seen = []

                def reply():
                    seen.append(self.requests[-1].headers['Range'])
                    return httpx.Response(206, content=prefix[:32768], headers={
                        'Content-Type': 'video/mp4', 'Content-Range': f'bytes 0-32767/{total}'})

                self.override[AVC] = reply
                self.assertEqual(self.parse(refresh=True).json()['error_code'], 'wechat_media')
                self.assertEqual(seen, ['bytes=0-32767'])
                self.assertFalse(self.app.state.grants.allows(1, 'media', AVC))

    def test_expanded_movie_metadata_requires_consistent_complete_ranges(self):
        self.use_site_policy()
        self.feed['videoUrl'] = AVC
        ftyp = atom(b'ftyp', b'isom' + b'avc1')
        original = video_prefix(b'avc1')[len(ftyp):]
        file = ftyp + atom(b'moov', atom(b'free', bytes(48000)) + original[8:])
        total = len(file)
        for body, interval in [(file, f'bytes 0-{total - 1}/{total + 1}'),
                               (file[:-1], f'bytes 0-{total - 1}/{total}'),
                               (file, f'bytes 1-{total}/{total + 1}')]:
            with self.subTest(interval=interval, actual=len(body)):
                replies = iter([httpx.Response(206, content=file[:32768], headers={
                    'Content-Type': 'video/mp4', 'Content-Range': f'bytes 0-32767/{total}'}),
                    httpx.Response(206, content=body, headers={
                        'Content-Type': 'video/mp4', 'Content-Range': interval})])
                self.override[AVC] = lambda: next(replies)
                self.assertEqual(self.parse(refresh=True).json()['error_code'], 'wechat_media')
                self.assertFalse(self.app.state.grants.allows(1, 'media', AVC))

    def test_invalid_tail_range_and_payload_codec_strings_never_grant_a_download(self):
        self.use_site_policy()
        self.feed['videoUrl'] = AVC
        ftyp = atom(b'ftyp', b'isom' + b'avc1')
        tail = video_prefix(b'avc1')[len(ftyp):]
        payload = ftyp + atom(b'mdat', tail + bytes(70000))
        start = len(payload)
        total = start + len(tail)
        headers = {'Content-Type': 'video/mp4'}
        for code, interval, data in [(200, '', tail), (206, f'bytes 0-{len(tail)-1}/{len(tail)}', tail),
                                     (206, f'bytes {start}-{total-2}/{total-1}', tail[:-1]),
                                     (206, f'bytes {start}-{total-1}/{total}', tail[:-1]),
                                     (206, f'bytes {start}-{total-1}/{total}', bytes(len(tail)))]:
            self.requests.clear()
            replies = iter([httpx.Response(206, content=payload[:32768], headers={**headers,
                            'Content-Range': f'bytes 0-32767/{total}'}),
                            httpx.Response(code, content=data, headers={**headers, 'Content-Range': interval})])
            self.override[AVC] = lambda: next(replies)
            self.assertEqual(self.parse().json()['error_code'], 'wechat_media')
            self.assertEqual([r.headers['Range'] for r in self.requests[2:]],
                             ['bytes=0-32767', f'bytes={start}-{total-1}'])
            self.assertFalse(self.app.state.grants.allows(1, 'media', AVC))
        self.requests.clear()
        self.override[AVC] = lambda: httpx.Response(200, content=payload, headers=headers)
        self.assertEqual(self.parse().json()['error_code'], 'wechat_media')
        self.assertEqual(len(self.requests), 3)

    def test_keep_the_working_variant_and_reject_unrelated_duration(self):
        self.use_site_policy()
        self.feed.update(videoUrl=AVC, h265VideoInfo={'videoUrl': HEVC})
        self.override[AVC] = lambda: httpx.Response(200, content=video_prefix(b'avc1', 10100),
                                                   headers={'Content-Type': 'video/mp4'})
        self.assertEqual([f['url'] for f in self.parse().json()['data']['formats']], [AVC])
        self.override[AVC] = lambda: httpx.Response(403)
        data = self.parse(refresh=True).json()['data']
        self.assertEqual((data['url'], len(data['formats'])), (HEVC, 1))
        self.feed['videoUrl'] = HEVC
        self.assertEqual(len(self.parse(refresh=True).json()['data']['formats']), 1)

    def test_other_platform_routes_remain_available(self):
        with patch.object(media_api, "_ytdlp_extract", return_value={"url": "https://example.com/test.mp4"}):
            self.assertEqual(self.parse("https://example.com/test").status_code, 200)
        self.assertEqual(self.requests, [])

    def test_live_mode_suggests_work_parser_for_channels_shares(self):
        with (
            patch.object(live_api, "_validate_remote_url"),
            patch.object(live_api, "resolve_live", side_effect=RuntimeError("no live stream")),
        ):
            result = self.client.post("/api/live/parse", json={"url": SHORT})
        self.assertEqual(result.status_code, 422)
        self.assertIn("作品解析", result.json()["error"])
        self.assertEqual(result.json()["preview_url"], LONG)
        self.assertEqual(self.requests, [])
