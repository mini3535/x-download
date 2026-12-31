from __future__ import annotations

import asyncio
import json
import os
import time
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import live_api, media_api, site_wechat, wechat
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
            data = b"0000ftypisom" + header(0, 0, 0) + video
            self.assertEqual(wechat._track_size(data), {"width": 576, "height": 768})
            for invalid in (data[:-1], video[4:], header(2, 123, 456), header(version, 0, 480)):
                self.assertEqual(wechat._track_size(invalid), {})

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
        app.state.wechat = site_wechat.SiteWeChat()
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
        self.extra = {"author": {"name": "作者"}, "source": "wechat-channels", "video_url": AVC}
        self.mto = {'author': '作者', 'description': '公开作品', 'h264_url': AVC, 'h265_url': HEVC}
        self.override = {}
        client = httpx.AsyncClient
        transport = httpx.MockTransport(self.respond)
        self.enterContext(patch.object(httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw)))

    def respond(self, request):
        self.requests.append(request)
        if str(request.url) in self.override:
            return self.override[str(request.url)]()
        if str(request.url) == LONG:
            return httpx.Response(200, headers={"Set-Cookie": "preview=sample"})
        if request.url.path.endswith("get_feed_info"):
            return httpx.Response(200, json={"data": {
                "feedInfo": self.feed, "authorInfo": {"nickname": "作者"},
            }})
        if request.url.host == "ynvan.com":
            return httpx.Response(200, json={"data": self.extra})
        if str(request.url) == 'https://v.mtotech.com/api/resolve':
            return httpx.Response(200, json={'ok': True, 'data': self.mto}, headers={'Set-Cookie': 'mto=test'})
        if str(request.url) in (AVC, HEVC):
            codec = b"avc1" if str(request.url) == AVC else b"hvc1"
            if shared():
                content = video_prefix(codec).ljust(32768, b'\0')
                return httpx.Response(206, content=content, headers={'Content-Type': 'video/mp4',
                                      'Content-Range': 'bytes 0-32767/98765'})
            content = atom(b"ftyp", b"isom" + codec) + atom(b"moov", movie_header())
            return httpx.Response(206, content=content, headers={"Content-Range": f"bytes 0-{len(content)-1}/9876"})
        if request.url.path == "/expired":
            return httpx.Response(200, text="expired")
        self.fail(f"Unexpected request to {request.url.host}")

    def parse(self, url=SHORT, **kwargs):
        return self.client.post("/api/parse", json={"url": url, **kwargs})

    def use_site_policy(self, flag="0", ask="1"):
        self.enterContext(patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='1',
                                     XDOWNLOAD_WECHAT_PUBLIC=flag, XDOWNLOAD_WECHAT_ASK=ask))
        return self.client.get("/api/health").json()

    def mto_requests(self):
        return [r for r in self.requests if r.url.host == 'v.mtotech.com']

    def offer(self):
        reply = self.parse().json()
        self.assertTrue(reply['can_retry_mto'])
        self.assertFalse(reply['can_retry_public'])
        return reply['wechat_offer']

    def confirm(self, token=None, url=SHORT):
        return self.parse(url, wechat_mto=True, wechat_offer=token or self.offer())

    def test_site_ask_requires_one_explicit_confirmation_and_keeps_parameters_private(self):
        health = self.use_site_policy()
        self.assertEqual((health['wechat_mode'], health['wechat_provider']), ('ask', 'mto'))
        self.assertFalse(health['wechat_public'])
        for opts in ({}, {'wechat_public': True}, {'wechat_public': 'true'}, {'wechat_public': 1},
                     {'wechat_public': False}, {'wechat_mto': 1}, {'wechat_mto': 'true'}, {'wechat_mto': False}):
            reply = self.parse(**opts)
            self.assertEqual(reply.status_code, 422)
            self.assertTrue(reply.json()['can_retry_mto'])
            self.assertEqual(reply.json()['error_code'], 'wechat_no_video')
        self.assertFalse(media_api._cache)
        self.assertFalse(self.mto_requests())
        self.feed['description'] = '第一行\n\n作品文案'
        self.mto.update(description=' 第一行 作品文案 ', cover_url='https://example.qpic.cn/untrusted')
        reply = self.parse(MP + '?origin=hidden').json()
        response = self.confirm(reply['wechat_offer'], LONG + '&tracking=hidden#private')
        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertEqual((data['wechat_resolver'], data['url'], data['source']), ('mto', AVC, SHORT))
        self.assertEqual((data['title'], data['desc'], data['thumbnail']), ('第一行', self.feed['description'], ''))
        self.assertEqual([f['quality'] for f in data['formats']], ['H.264', 'H.265'])
        for item in data['formats']:
            self.assertEqual((item['width'], item['height'], item['duration'], item['filesize']), (576, 1024, 15.103, 98765))
        self.assertNotIn('wechat_offer', response.text)
        sent, = self.mto_requests()
        self.assertEqual((sent.method, str(sent.url), json.loads(sent.content)), ('POST', site_wechat._API, {'url': SHORT}))
        for req in [sent, *self.requests[-2:]]:
            self.assertTrue({'cookie', 'authorization', 'origin', 'referer', 'x-forwarded-for'}.isdisjoint(req.headers))
            self.assertEqual(req.headers['accept-encoding'], 'identity')
        self.assertEqual([r.headers['range'] for r in self.requests[-2:]], ['bytes=0-32767'] * 2)
        self.assertNotIn('ynvan.com', [r.url.host for r in self.requests])

    def test_legacy_desktop_incomplete_share_distinguishes_cover_from_empty_data(self):
        self.extra.update(incomplete=True, video_url='', formats=[])
        self.assertEqual(self.parse().json()['error_code'], 'wechat_provider_empty')
        self.feed['coverUrl'] = 'https://example.qpic.cn/cover'
        reply = self.parse().json()
        self.assertEqual(reply['error_code'], 'wechat_provider_cover_only')
        self.assertFalse(reply['success'])
        self.assertFalse(reply['can_retry_public'])
        self.assertEqual(reply['data']['formats'], [])
        self.assertEqual(reply['data']['thumbnail'], self.feed['coverUrl'])
        self.assertEqual(reply['preview_url'], LONG)
        self.extra['incomplete'] = False
        self.assertEqual(self.parse().json()['error_code'], 'wechat_provider_empty')

    def test_disabled_site_cannot_be_overridden_by_request(self):
        self.assertEqual(self.use_site_policy(ask='0')['wechat_mode'], 'off')
        response = self.parse(wechat_public=True).json()
        self.assertNotIn('wechat_offer', response)
        self.assertIn('x wechat ask', response['error'])
        self.assertEqual(self.confirm('a' * 32).status_code, 403)
        self.assertFalse(self.mto_requests())
        self.assertNotIn('ynvan.com', [r.url.host for r in self.requests])
        with patch.dict(os.environ, XDOWNLOAD_WECHAT_PUBLIC='unknown', XDOWNLOAD_WECHAT_ASK='1'):
            self.assertEqual(wechat.public_resolver_mode(), 'off')

    def test_site_rejects_old_foreign_expired_and_replayed_confirmations(self):
        self.use_site_policy()
        old, current = self.offer(), self.offer()
        for token in (None, 0, {}, [current], old, 'a' * 32):
            self.assertEqual(self.parse(wechat_mto=True, wechat_offer=token).status_code, 403)
        self.assertEqual(self.confirm(current, SHORT + 'other').status_code, 403)
        self.owner = 2
        self.assertEqual(self.confirm(current).status_code, 403)
        self.owner = 1
        with patch.dict(os.environ, XDOWNLOAD_WECHAT_ASK='0'):
            self.assertEqual(self.confirm(current).status_code, 403)
        with patch('backend.site_wechat.time.monotonic', return_value=time.monotonic() + 601):
            self.app.state.wechat.prune()
        self.assertEqual(self.confirm(current).status_code, 403)
        self.assertFalse(self.mto_requests())
        fresh = self.offer()
        self.assertEqual(self.confirm(fresh).status_code, 200)
        self.assertEqual(self.confirm(fresh).status_code, 403)
        self.assertEqual(len(self.mto_requests()), 1)

    def test_site_only_wechat_never_uses_third_party_cache_or_automatic_mode(self):
        self.assertEqual(self.use_site_policy(flag='1')['wechat_mode'], 'ask')
        for value in [False, True, 'true', 1, None]:
            self.assertEqual(self.parse(wechat_public=value).json()['error_code'], 'wechat_no_video')
        self.assertFalse(self.mto_requests())
        self.assertEqual(self.confirm().json()['data']['wechat_resolver'], 'mto')
        for opts in ({}, {'wechat_public': False}, {'wechat_public': True}, {'refresh': True}):
            result = self.parse(LONG, **opts).json()
            self.assertEqual(result['error_code'], 'wechat_no_video')
            self.assertEqual(result['data']['wechat_resolver'], 'official')
            self.assertFalse(result['data']['formats'])
        self.assertEqual(len(self.mto_requests()), 1)
        self.assertNotIn('ynvan.com', [r.url.host for r in self.requests])

    def test_no_cross_provider_or_legacy_endpoint_consent(self):
        self.use_site_policy(flag='1')
        token = self.offer()
        payload = dict(url=SHORT, wechat_mto=True, wechat_offer=token)
        for conflict in ({'wechat_public':True}, {'youtube_public':True}, {'youtube_offer': token}):
            self.assertEqual(self.parse(**payload, **conflict).status_code, 400)
        self.assertEqual(self.client.post('/api/info', json=payload).status_code, 400)
        self.assertNotIn('wechat_offer', self.client.post('/api/info', json={'url': SHORT}).json())
        self.assertEqual(self.client.post('/api/download', json=payload).status_code, 400)
        self.assertFalse(self.mto_requests())
        self.assertNotIn('ynvan.com', [r.url.host for r in self.requests])

    def test_platform_restrictions_prevent_forwarding_and_discard_media(self):
        self.assertEqual(self.use_site_policy(flag="1")["wechat_mode"], "ask")
        for example, code in [({"errMsg": {"type": 2}, "feedInfo": {"videoUrl": AVC}}, "restricted"),
                              ({"errMsg": {"type": "2"}}, "restricted"), ({}, "official_reply")]:
            with patch.object(wechat, "_official_feed", return_value=example):
                reply = self.parse(wechat_public=True).json()
                self.assertEqual(reply["error_code"], "wechat_" + code)
                self.assertFalse(reply["can_retry_public"])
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
                self.assertEqual(reply['error_code'], 'wechat_identity')
        self.feed['videoUrl'] = 'https://finder.video.qq.com/expired'
        reply = self.parse().json()
        self.assertEqual(reply['error_code'], 'wechat_media')
        self.assertNotIn('wechat_offer', reply)
        self.assertFalse(self.mto_requests())

    def test_only_matching_work_is_probed_and_untrusted_cdn_urls_are_rejected(self):
        self.use_site_policy()
        for change in [{'description': '公开作品，另一条'}, {'author': '其他'}, {'author': None}, {'description': []}]:
            with patch.dict(self.mto, change):
                self.assertEqual(self.confirm().json()['error_code'], 'wechat_mto_mismatch')
        for bad in ['https://finder.video.qq.com.unrelated.example/x', 'https://user@finder.video.qq.com/file',
                    AVC + '#private', AVC.replace('https:', 'http:'), AVC.replace('.com/', '.com:8443/'),
                    AVC + '\\other', AVC + 'x' * 8192, {'url': AVC}, 'https://example.qpic.cn/poster']:
            with patch.dict(self.mto, h264_url=bad, h265_url=''):
                self.assertEqual(self.confirm().json()['error_code'], 'wechat_mto_media')
        self.assertTrue(all(r.url.host in ('channels.weixin.qq.com', 'v.mtotech.com') for r in self.requests))
        self.assertFalse(media_api._cache)

    def test_mto_errors_are_redacted_and_do_not_retry_or_follow_redirects(self):
        self.use_site_policy()
        for status, reason in ((302, 'denied'), (401, 'denied'), (403, 'denied'), (422, 'empty'), (503, 'network')):
            self.override[site_wechat._API] = lambda: httpx.Response(status, text='hidden', headers={'Location': AVC})
            reply = self.confirm().json()
            self.assertEqual(reply['error_code'], 'wechat_mto_' + reason)
            self.assertNotIn('hidden', str(reply))
            self.assertNotIn('wechat_offer', reply)
        self.assertEqual(len(self.mto_requests()), 5)
        self.assertFalse(any(r.url.host == 'finder.video.qq.com' for r in self.requests))
        for payload in [None, [], 'hidden', {'ok': 1, 'data': self.mto}, {'ok': False, 'data': self.mto},
                        {'ok': True, 'data': ['hidden']}, {'ok': True, 'data': {'cover_url': AVC}}]:
            self.override[site_wechat._API] = lambda: httpx.Response(200, json=payload)
            reply = self.confirm().json()
            self.assertEqual(reply['error_code'], 'wechat_mto_empty')
            self.assertNotIn('hidden', str(reply))
        self.override[site_wechat._API] = lambda: httpx.Response(200, content=b' ' * (512 * 1024) + b'{}')
        self.assertEqual(self.confirm().json()['error_code'], 'wechat_mto_empty')
        for failure in (httpx.ReadTimeout('hidden'), asyncio.TimeoutError()):
            with patch.object(site_wechat, '_mto_feed', side_effect=failure) as send:
                token = self.offer()
                self.assertEqual(self.confirm(token).json()['error_code'], 'wechat_mto_network')
                self.assertEqual(self.confirm(token).json()['error_code'], 'wechat_offer_expired')
                send.assert_awaited_once_with(SHORT)

    def test_mto_rate_limit_applies_to_all_members_and_respects_retry_after(self):
        self.use_site_policy()
        self.override[site_wechat._API] = lambda: httpx.Response(429, headers={'Retry-After': '120'})
        self.assertEqual(self.confirm().json()['error_code'], 'wechat_mto_limited')
        self.assertGreaterEqual(self.app.state.wechat.retry_after, time.monotonic() + 118)
        self.owner = 2
        self.assertEqual(self.confirm().json()['error_code'], 'wechat_mto_limited')
        self.assertEqual(len(self.mto_requests()), 1)
        self.assertEqual(site_wechat._retry_delay('invalid'), 60)
        self.assertEqual(site_wechat._retry_delay('Thu, 01 Jan 1970 00:00:00 GMT'), 1)

    def test_mto_rejects_expired_partial_non_video_and_inconsistent_variants(self):
        self.use_site_policy()
        self.mto['h265_url'] = ''
        mp4 = video_prefix(b'avc1')
        headers = {'Content-Type': 'video/mp4'}
        for status, raw, more in [(200, b'not mp4', {}), (200, atom(b'ftyp', b'avc1'), {}),
                                  (200, mp4, {'Content-Type': 'text/html'}), (200, mp4, {'Content-Length': '999999'}),
                                  (206, mp4, {'Content-Range': 'bytes 1-200/201'}), (206, mp4, {}),
                                  (200, video_prefix(b'junk'), {}), (302, mp4, {'Location': HEVC}), (403, mp4, {})]:
            self.override[AVC] = lambda: httpx.Response(status, content=raw, headers={**headers, **more})
            self.assertEqual(self.confirm().json()['error_code'], 'wechat_mto_media')
        self.mto['h265_url'] = HEVC
        self.override[AVC] = lambda: httpx.Response(200, content=video_prefix(b'avc1', 10100), headers=headers)
        self.assertEqual(self.confirm().json()['error_code'], 'wechat_mto_media')
        self.override[AVC] = lambda: httpx.Response(403)
        data = self.confirm().json()['data']
        self.assertEqual((data['url'], len(data['formats'])), (HEVC, 1))
        self.mto['h264_url'] = HEVC
        self.assertEqual(len(self.confirm().json()['data']['formats']), 1)

    def test_official_media_skips_public_service(self):
        self.feed["h264VideoInfo"] = {"videoUrl": AVC}
        self.use_site_policy()
        result = self.parse(wechat_public=True).json()["data"]
        self.assertEqual((result["url"], result["wechat_resolver"]), (AVC, "official"))
        self.assertEqual(self.parse(wechat_public=False).json()["data"], result)
        self.assertNotIn("ynvan.com", [r.url.host for r in self.requests])
        self.assertFalse(self.mto_requests())

    def test_public_fallback_strips_share_parameters_and_verifies_both_encodings(self):
        self.extra.update(video_url=HEVC, formats=[{"url": HEVC}, {"url": AVC}])
        result = self.parse(LONG + "&from=private#fragment")
        self.assertEqual(result.status_code, 200)
        data = result.json()["data"]
        self.assertEqual((data["uploader"], data["digg_count"]), ("作者", "256"))
        self.assertEqual((data["source"], data["url"]), (SHORT, AVC))
        self.assertEqual([f["quality"] for f in data["formats"]], ["H.264", "H.265"])
        self.assertEqual(data["formats"][0]["filesize"], 9876)
        public, = [r for r in self.requests if r.url.host == "ynvan.com"]
        self.assertEqual(dict(public.url.params), {"url": SHORT})
        self.assertNotIn("cookie", public.headers)
        self.assertNotIn("authorization", public.headers)
        probes = [r for r in self.requests if r.url.host.endswith("video.qq.com")]
        self.assertEqual([r.headers["range"] for r in probes], ["bytes=0-32767"] * 2)
        count = len(self.requests)
        self.assertEqual(self.parse().json(), result.json())
        self.assertEqual(len(self.requests), count)
        with patch.object(media_api, "_proxy_stream", return_value={}) as stream:
            self.client.post("/api/download", json={"url": SHORT})
            self.assertEqual(stream.await_args.args[0], AVC)
            self.assertTrue(stream.await_args.kwargs["download"])
        self.assertEqual(len(self.requests), count)

    def test_expired_official_media_falls_back(self):
        self.feed["videoUrl"] = "https://finder.video.qq.com/expired"
        self.assertEqual(self.parse().json()["data"]["url"], AVC)

    def test_bad_variant_does_not_hide_a_playable_video(self):
        self.extra.update(video_url="https://finder.video.qq.com/expired", formats=[{"url": HEVC}])
        data = self.parse().json()["data"]
        self.assertEqual(data["url"], HEVC)
        self.assertEqual(len(data["formats"]), 1)

    def test_disabled_fallback_preserves_metadata_and_official_link(self):
        with patch.dict(os.environ, XDOWNLOAD_WECHAT_PUBLIC="0"):
            failure = self.parse()
        self.assertEqual(failure.status_code, 422)
        self.assertEqual(failure.json()["preview_url"], LONG)
        self.assertEqual(failure.json()["data"]["title"], "公开作品")
        self.assertNotIn("ynvan.com", [r.url.host for r in self.requests])
        self.assertTrue(self.parse().json()["success"])

    def test_timeout_or_untrusted_response_cannot_produce_a_download(self):
        with patch.object(wechat, "_public_feed", side_effect=httpx.ReadTimeout("timeout")):
            self.assertEqual(self.parse().status_code, 422)
        for changes in [
            {"author": {"name": "另一位作者"}}, {"source": "other"},
            {"video_url": "https://finder.video.qq.com.example/video.mp4"},
            {"video_url": "https://finder.video.qq.com/expired"},
        ]:
            with self.subTest(changes=changes), patch.dict(self.extra, changes):
                result = self.parse()
                self.assertEqual(result.status_code, 422)
                self.assertFalse(result.json()["data"]["formats"])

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
