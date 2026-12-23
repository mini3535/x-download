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


class ShareTests(unittest.TestCase):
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
            return httpx.Response(206, content=b"0000ftypisom" + codec,
                                  headers={"Content-Range": "bytes 0-15/9876"})
        if request.url.path == "/expired":
            return httpx.Response(200, text="expired")
        self.fail(f"Unexpected request to {request.url.host}")

    def parse(self, url=SHORT):
        return self.client.post("/api/parse", json={"url": url})

    def test_official_media_skips_public_service(self):
        self.feed["h264VideoInfo"] = {"videoUrl": AVC}
        self.assertEqual(self.parse().json()["data"]["url"], AVC)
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
