from __future__ import annotations

import os
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import live_api, media_api, wechat

SHORT = "https://weixin.qq.com/sph/Example_123"
LONG = "https://channels.weixin.qq.com/finder-preview/pages/sph?id=Example_123"
AVC = "https://finder.video.qq.com/standard.mp4"
HEVC = "https://example.finder.video.qq.com/small.mp4"


def atom(name, data, *, large=False):
    size = len(data) + (16 if large else 8)
    if large:
        return (1).to_bytes(4, "big") + name + size.to_bytes(8, "big") + data
    return size.to_bytes(4, "big") + name + data


def movie_header(version=0, scale=1000, ticks=15103):
    width = 4 if version == 0 else 8
    data = bytes([version]) + bytes(3 + 2 * width) + scale.to_bytes(4, "big") + ticks.to_bytes(width, "big")
    return atom(b"mvhd", data + bytes(80))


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
        for url in [SHORT, SHORT + "/?tracking=1#text", LONG, LONG + "&from=user"]:
            self.assertEqual(wechat.channels_share_id(url), "Example_123")

    def test_ambiguous_or_unrelated_links_are_not_forwarded(self):
        for url in [
            SHORT.replace(".com", ".com.example"), SHORT.replace("//", "//user@"),
            SHORT.replace(".com", ".com:80"), SHORT + "/other", SHORT + "%2Fother",
            LONG + "&id=duplicate", LONG + "&id=", SHORT + "x" * 129, SHORT + " ",
        ]:
            with self.subTest(url=url):
                self.assertEqual(wechat.channels_share_id(url), "")


class ParserTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(media_api.router)
        app.include_router(live_api.router)
        self.client = self.enterContext(TestClient(app))
        self.enterContext(patch.dict(os.environ, XDOWNLOAD_WECHAT_PUBLIC="1"))
        self.enterContext(patch.object(media_api, "_cache", {}))
        self.requests = []
        self.feed = {"description": "公开作品", "likeCountFmt": "256"}
        self.extra = {"author": {"name": "作者"}, "source": "wechat-channels", "video_url": AVC}
        client = httpx.AsyncClient
        transport = httpx.MockTransport(self.respond)
        self.enterContext(patch.object(httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw)))

    def respond(self, request):
        self.requests.append(request)
        if str(request.url) == LONG:
            return httpx.Response(200, headers={"Set-Cookie": "preview=sample"})
        if request.url.path.endswith("get_feed_info"):
            return httpx.Response(200, json={"data": {
                "feedInfo": self.feed, "authorInfo": {"nickname": "作者"},
            }})
        if request.url.host == "ynvan.com":
            return httpx.Response(200, json={"data": self.extra})
        if str(request.url) in (AVC, HEVC):
            codec = b"avc1" if str(request.url) == AVC else b"hvc1"
            content = atom(b"ftyp", b"isom" + codec) + atom(b"moov", movie_header())
            return httpx.Response(206, content=content, headers={"Content-Range": f"bytes 0-{len(content)-1}/9876"})
        if request.url.path == "/expired":
            return httpx.Response(200, text="expired")
        self.fail(f"Unexpected request to {request.url.host}")

    def parse(self, url=SHORT, **kwargs):
        return self.client.post("/api/parse", json={"url": url, **kwargs})

    def use_site_policy(self, flag="0", ask="1"):
        self.enterContext(patch.object(wechat, "shared", return_value=True))
        self.enterContext(patch.dict(os.environ, XDOWNLOAD_WECHAT_PUBLIC=flag, XDOWNLOAD_WECHAT_ASK=ask))
        return self.client.get("/api/health").json()

    def test_site_ask_requires_one_explicit_boolean_and_keeps_parameters_private(self):
        health = self.use_site_policy()
        self.assertEqual(health["wechat_mode"], "ask")
        self.assertFalse(health["wechat_public"])
        for opts in ({}, {"wechat_public": "true"}, {"wechat_public": 1}, {"wechat_public": False}):
            reply = self.parse(**opts)
            self.assertEqual(reply.status_code, 422)
            self.assertTrue(reply.json()["can_retry_public"])
            self.assertEqual(reply.json()["error_code"], "wechat_no_video")
        self.assertFalse(media_api._cache)
        self.assertNotIn("ynvan.com", [r.url.host for r in self.requests])
        response = self.parse(LONG + "&tracking=hidden#private", wechat_public=True)
        self.assertEqual(response.json()["data"]["url"], AVC)
        sent, = [r for r in self.requests if r.url.host == "ynvan.com"]
        self.assertEqual(dict(sent.url.params), {"url": SHORT})
        self.assertNotIn("cookie", sent.headers)
        self.assertNotIn("authorization", sent.headers)
        self.assertTrue(self.parse().json()["success"])  # Reuse a good URL without another submission.
        self.assertTrue(self.parse(refresh=True).json()["can_retry_public"])
        self.assertEqual(len([r for r in self.requests if r.url.host == "ynvan.com"]), 1)

    def test_incomplete_share_distinguishes_cover_from_empty_data(self):
        self.use_site_policy()
        self.extra.update(incomplete=True, video_url="", formats=[])
        self.assertEqual(self.parse(wechat_public=True).json()["error_code"], "wechat_provider_empty")
        self.feed["coverUrl"] = "https://example.qpic.cn/cover"
        reply = self.parse(wechat_public=True).json()
        self.assertEqual(reply["error_code"], "wechat_provider_cover_only")
        self.assertFalse(reply["success"])
        self.assertFalse(reply["can_retry_public"])
        self.assertEqual(reply["data"]["formats"], [])
        self.assertEqual(reply["data"]["thumbnail"], self.feed["coverUrl"])
        self.assertEqual(reply["preview_url"], LONG)
        self.extra["incomplete"] = False
        self.assertEqual(self.parse(wechat_public=True).json()["error_code"], "wechat_provider_empty")

    def test_disabled_site_cannot_be_overridden_by_request(self):
        self.assertEqual(self.use_site_policy(ask="0")["wechat_mode"], "off")
        response = self.parse(wechat_public=True).json()
        self.assertFalse(response["can_retry_public"])
        self.assertIn("x wechat ask", response["error"])
        self.assertNotIn("ynvan.com", [r.url.host for r in self.requests])
        with patch.dict(os.environ, XDOWNLOAD_WECHAT_PUBLIC="unknown", XDOWNLOAD_WECHAT_ASK="1"):
            self.assertEqual(wechat.public_resolver_mode(), "off")

    def test_consent_on_first_submit_does_not_override_official_choice_or_share_cache(self):
        self.use_site_policy()
        data = self.parse(wechat_public=True).json()["data"]
        self.assertEqual((data["wechat_resolver"], data["duration"]), ("public", 15.103))
        self.assertEqual(data["formats"][0]["duration"], data["duration"])
        self.assertEqual(sum(r.url.path.endswith("get_feed_info") for r in self.requests), 1)
        for mode in ("0", "1"):
            with patch.dict(os.environ, XDOWNLOAD_WECHAT_PUBLIC=mode):
                result = self.parse(LONG, wechat_public=False).json()
                self.assertEqual(result["error_code"], "wechat_no_video")
                self.assertEqual(result["data"]["wechat_resolver"], "official")
                self.assertFalse(result["data"]["formats"])
        self.assertEqual(self.parse(wechat_public=True).json()["data"], data)
        self.assertEqual(sum(r.url.host == "ynvan.com" for r in self.requests), 1)

    def test_only_wechat_disables_automatic_fallback_even_without_a_cached_result(self):
        self.use_site_policy(flag="1")
        for value in [False, "true", 1, None]:
            self.assertEqual(self.parse(wechat_public=value).json()["error_code"], "wechat_no_video")
        self.assertNotIn("ynvan.com", [r.url.host for r in self.requests])
        self.assertEqual(self.parse().json()["data"]["wechat_resolver"], "public")

    def test_platform_restrictions_prevent_forwarding_and_discard_media(self):
        self.assertEqual(self.use_site_policy(flag="1")["wechat_mode"], "auto")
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

    def test_site_diagnoses_network_provider_mismatch_and_unplayable_media(self):
        self.use_site_policy()
        with patch.object(wechat, "_official_feed", side_effect=httpx.ReadTimeout("hidden")):
            reply = self.parse().json()
            self.assertEqual(reply["error_code"], "wechat_official_network")
            self.assertIn("x diagnose", reply["error"])
            self.assertNotIn("hidden", reply["error"])
        with patch.object(wechat, "_public_feed", side_effect=httpx.ConnectError("hidden")):
            reply = self.parse(wechat_public=True).json()
            self.assertEqual(reply["error_code"], "wechat_provider_network")
            self.assertFalse(reply["can_retry_public"])
        for change, code in [({"share_url": SHORT + "other"}, "mismatch"),
                             ({"page_url": LONG + "other"}, "mismatch"),
                             ({"video_url": "https://finder.video.qq.com/expired"}, "media"),
                             ({"video_url": ""}, "provider_empty")]:
            with patch.dict(self.extra, change):
                reply = self.parse(wechat_public=True).json()
                self.assertEqual(reply["error_code"], "wechat_" + code)
                self.assertFalse(reply["can_retry_public"])
        self.assertFalse(media_api._cache)

    def test_official_media_skips_public_service(self):
        self.feed["h264VideoInfo"] = {"videoUrl": AVC}
        self.use_site_policy()
        result = self.parse(wechat_public=True).json()["data"]
        self.assertEqual((result["url"], result["wechat_resolver"]), (AVC, "official"))
        self.assertEqual(self.parse(wechat_public=False).json()["data"], result)
        self.assertNotIn("ynvan.com", [r.url.host for r in self.requests])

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
