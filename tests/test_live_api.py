from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import live_api


class LiveParserTests(unittest.TestCase):
    def test_proxy_dns_requires_local_proxy_and_only_synthetic_answers(self):
        url = "https://cdn.example/stream.m3u8"
        answer = (2, 1, 6, "", ("198.18.0.10", 443))
        private = (2, 1, 6, "", ("10.0.0.2", 443))
        with (
            patch.object(live_api.socket, "getaddrinfo", return_value=[answer]) as lookup,
            patch.object(live_api.urllib.request, "getproxies", return_value={}) as proxies,
            patch.object(live_api.urllib.request, "proxy_bypass", return_value=False),
        ):
            with self.assertRaises(ValueError):
                live_api._validate_remote_url(url)
            proxies.return_value = {"https": "http://127.0.0.1:8080"}
            live_api._validate_remote_url(url)
            with self.assertRaises(ValueError):
                live_api._validate_remote_url("https://198.18.0.10/stream.m3u8")
            lookup.return_value = [answer, private]
            with self.assertRaises(ValueError):
                live_api._validate_remote_url(url)

    def test_hls_media_playlist_status(self):
        item = {"url": "https://cdn.example/video.m3u8", "http_headers": {}}
        for body, expected in [
            ("#EXTINF:3,", True), ("#EXT-X-PART:DURATION=1", True),
            ("#EXTINF:3,\nvideo.ts\n#EXT-X-ENDLIST", False),
            ("#EXT-X-PLAYLIST-TYPE:VOD", False), ("#EXT-X-STREAM-INF:BANDWIDTH=500000", None),
        ]:
            with self.subTest(body=body), patch.object(live_api, "_read_manifest", return_value=(body, item["url"])):
                self.assertIs(live_api._hls_live_status(item), expected)

    def test_direct_flv_checks_magic_bytes_and_distinguishes_files(self):
        session = MagicMock()
        url = "https://cdn.example/video.flv"
        with patch.object(live_api, "_safe_urlopen") as open_url:
            response = open_url.return_value.__enter__.return_value
            response.read.return_value = b"<ht"
            with self.assertRaisesRegex(RuntimeError, "FLV"):
                live_api._get_streams(session, url, {})
            session.streams.assert_not_called()
            response.read.return_value = b"FLV"
            response.headers = {"Content-Length": "1000"}
            meta = {}
            live_api._get_streams(SimpleNamespace(streams=lambda url: {"best": url}), url, meta)
            self.assertFalse(meta["is_live"])

    def test_media_headers_exclude_cookies_and_auth(self) -> None:
        headers = live_api._safe_media_headers(
            {
                "Referer": "https://example.com/",
                "User-Agent": "player",
                "Cookie": "private=secret",
                "Authorization": "Bearer secret",
            }
        )
        self.assertEqual(headers, {"Referer": "https://example.com/", "User-Agent": "player"})

    def test_remote_url_validation_blocks_private_hosts(self) -> None:
        with self.assertRaisesRegex(ValueError, "内网"):
            live_api._validate_remote_url("http://127.0.0.1/live.m3u8")
        with self.assertRaisesRegex(ValueError, "用户名或密码"):
            live_api._validate_remote_url("https://user:pass@example.com/live")

    def test_validated_redirect_handler_blocks_private_destination(self) -> None:
        handler = live_api._ValidatedRedirectHandler()
        request = live_api.urllib.request.Request("https://example.com/start")
        with self.assertRaisesRegex(ValueError, "内网"):
            handler.redirect_request(request, None, 302, "Found", {}, "http://127.0.0.1/private")

    def test_manifest_endpoint_rejects_private_redirect_target(self) -> None:
        app = FastAPI()
        app.include_router(live_api.router)
        with (
            patch.object(live_api, "_validate_remote_url", return_value=None),
            patch.object(
                live_api,
                "_fetch_manifest",
                side_effect=ValueError("不能请求本机、内网或保留网段地址"),
            ),
        ):
            response = TestClient(app).get(
                "/api/live/manifest", params={"url": "https://cdn.example/live.m3u8"}
            )
        self.assertEqual(response.status_code, 502)
        self.assertIn("内网", response.text)

    def test_streamlink_formats_are_normalized(self) -> None:
        class FakeStreamlink:
            def __init__(self) -> None:
                self.options = {}

            def set_option(self, key, value) -> None:
                self.options[key] = value

            def streams(self, _url):
                return {
                    "720p": SimpleNamespace(url="https://cdn.example/live-720.m3u8"),
                    "best": SimpleNamespace(url="https://cdn.example/live-best.m3u8"),
                }

        with patch.object(live_api, "Streamlink", FakeStreamlink):
            result = live_api._streamlink_extract("https://www.twitch.tv/example")

        self.assertEqual(result["platform"], "Twitch")
        self.assertTrue(result["is_live"])
        self.assertEqual([item["stream_name"] for item in result["formats"]], ["best", "720p"])
        self.assertEqual(result["formats"][0]["protocol"], "simpleNamespace".lower())

    def test_falls_back_to_ytdlp_when_streamlink_fails(self) -> None:
        expected = {"is_live": True, "formats": [{"url": "https://cdn.example/live.m3u8"}]}
        with (
            patch.object(live_api, "_streamlink_extract", side_effect=RuntimeError("no plugin")),
            patch.object(live_api, "_ytdlp_extract", return_value=expected),
        ):
            self.assertEqual(live_api.resolve_live("https://example.com/live"), expected)

    def test_direct_hls_retries_with_streamlink_hls_scheme(self) -> None:
        class FakeSession:
            def __init__(self) -> None:
                self.calls = []

            def streams(self, url):
                self.calls.append(url)
                return {"best": SimpleNamespace(url="https://cdn.example/live.m3u8")} if url.startswith("hls://") else {}

        session = FakeSession()
        result = live_api._get_streams(session, "https://cdn.example/master.m3u8")
        self.assertIn("best", result)
        self.assertEqual(session.calls, ["https://cdn.example/master.m3u8", "hls://https://cdn.example/master.m3u8"])

    def test_manifest_rewrites_nested_playlists_segments_and_keys(self) -> None:
        text = (
            "#EXTM3U\n"
            "#EXT-X-KEY:METHOD=AES-128,URI=\"keys/live.key\"\n"
            "nested/variant.m3u8\n"
            "segment-001.ts\n"
        )
        rewritten = live_api._rewrite_manifest(text, "https://cdn.example/live/master.m3u8", {})
        self.assertIn("/api/live/manifest?url=https%3A%2F%2Fcdn.example%2Flive%2Fnested%2Fvariant.m3u8", rewritten)
        self.assertIn("/api/live/media?url=https%3A%2F%2Fcdn.example%2Flive%2Fkeys%2Flive.key", rewritten)
        self.assertIn("/api/live/media?url=https%3A%2F%2Fcdn.example%2Flive%2Fsegment-001.ts", rewritten)

    def test_manifest_detects_playlist_uri_without_file_extension(self) -> None:
        text = (
            "#EXTM3U\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=1200000\n"
            "signed?token=variant\n"
            '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",URI="audio?token=track"\n'
            '#EXT-X-KEY:METHOD=AES-128,URI="key?token=secret"\n'
        )
        rewritten = live_api._rewrite_manifest(text, "https://cdn.example/live/master", {})
        self.assertEqual(rewritten.count("/api/live/manifest?"), 2)
        self.assertEqual(rewritten.count("/api/live/media?"), 1)
        self.assertIn("/api/live/manifest?url=https%3A%2F%2Fcdn.example%2Flive%2Fsigned%3Ftoken%3Dvariant", rewritten)

    def test_manifest_rewrites_relative_urls_against_redirect_target(self) -> None:
        class FakeResponse:
            class Headers:
                def get_content_charset(self):
                    return "utf-8"

            headers = Headers()

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def read(self, _size):
                return b"#EXTM3U\nsegment.ts\n"

            def geturl(self):
                return "https://cdn.example/redirected/master.m3u8"

        with (
            patch.object(live_api, "_validate_remote_url", return_value=None),
            patch.object(live_api, "_safe_urlopen", return_value=FakeResponse()),
        ):
            result = live_api._fetch_manifest("https://example.com/live", {})
        target = live_api.urllib.parse.parse_qs(result.split("?", 1)[1])["url"][0]
        self.assertEqual(target.strip(), "https://cdn.example/redirected/segment.ts")

    def test_streamlink_uses_configured_domain_scoped_cookies(self) -> None:
        class CookieStore:
            def __init__(self) -> None:
                self.values = []

            def update(self, jar) -> None:
                self.values.extend((cookie.domain, cookie.name, cookie.value) for cookie in jar)

            def set_cookie(self, cookie) -> None:
                self.values.append((cookie.domain, cookie.name, cookie.value))

            def set(self, name, value, domain, path, secure) -> None:
                self.values.append((domain, name, value))

        class FakeStreamlink:
            def __init__(self) -> None:
                self.http = SimpleNamespace(cookies=CookieStore(), close=lambda: None)

            def set_option(self, _key, _value) -> None:
                pass

        with TemporaryDirectory() as directory:
            cookie_file = Path(directory) / "cookies.txt"
            cookie_file.write_text(
                "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tshared-cookie\n",
                encoding="utf-8",
            )
            with (
                patch.object(live_api, "Streamlink", FakeStreamlink),
                patch.object(live_api, "ytdlp_cookiefile", return_value=str(cookie_file)),
                patch.object(
                    live_api,
                    "load_cookies",
                    return_value={"douyin_cookie": "sessionid=dy", "tiktok_cookie": "sessionid=tt"},
                ),
            ):
                session = live_api._new_streamlink_session()

        self.assertIn((".youtube.com", "SID", "shared-cookie"), session.http.cookies.values)
        self.assertIn((".douyin.com", "sessionid", "dy"), session.http.cookies.values)
        self.assertIn((".tiktok.com", "sessionid", "tt"), session.http.cookies.values)

    def test_ytdlp_single_live_url_is_used_without_formats(self) -> None:
        class FakeYDL:
            def __init__(self, _options) -> None:
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args) -> None:
                return None

            def extract_info(self, _url, download=False):
                self.assert_no_download = not download
                return {
                    "is_live": True,
                    "title": "Live now",
                    "url": "https://cdn.example/live.m3u8",
                }

        with patch.object(live_api.yt_dlp, "YoutubeDL", FakeYDL):
            result = live_api._ytdlp_extract("https://example.com/live")

        self.assertEqual(result["title"], "Live now")
        self.assertEqual(result["formats"][0]["url"], "https://cdn.example/live.m3u8")

    def test_api_rejects_non_http_urls(self) -> None:
        app = FastAPI()
        app.include_router(live_api.router)
        response = TestClient(app).post("/api/live/parse", json={"url": "ftp://example.com/live"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["success"])

    def test_api_returns_live_result(self) -> None:
        app = FastAPI()
        app.include_router(live_api.router)
        expected = {"is_live": True, "platform": "Twitch", "formats": [{"quality": "best"}]}
        with (
            patch.object(live_api, "_validate_remote_url", return_value=None),
            patch.object(live_api, "resolve_live", return_value=expected),
        ):
            response = TestClient(app).post(
                "/api/live/parse",
                json={"url": "https://www.twitch.tv/example"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"success": True, "data": expected})

    def test_recording_endpoint_queues_streamlink_quality(self) -> None:
        app = FastAPI()
        app.include_router(live_api.router)
        detail = {"formats": [{"stream_name": "best", "protocol": "hls"}]}
        with (
            patch.object(live_api, "_validate_remote_url", return_value=None),
            patch.object(live_api, "_streamlink_extract", return_value=detail),
            patch.object(live_api._record_executor, "submit", return_value=None),
        ):
            client = TestClient(app)
            response = client.post(
                "/api/live/recordings",
                json={"url": "https://www.twitch.tv/example", "stream_name": "best"},
            )
        self.assertEqual(response.status_code, 202)
        job = response.json()["data"]
        self.assertEqual(job["status"], "queued")
        self.assertTrue(job["filename"].endswith(".ts"))
        path = "/api/live/recordings/" + job["job_id"]
        self.assertEqual(client.get(path + "/file").status_code, 409)
        self.assertEqual(client.post(path + "/stop").status_code, 200)
        with patch.object(live_api, "_new_streamlink_session") as connect:
            live_api._record_worker(job["job_id"])
            connect.assert_not_called()
        stopped = client.get(path).json()["data"]
        self.assertEqual((stopped["status"], stopped["download_url"]), ("stopped", ""))
        with live_api._recordings_lock:
            live_api._recordings.pop(job["job_id"], None)

    def test_recording_rejects_completed_playlists(self):
        app = FastAPI()
        app.include_router(live_api.router)
        with (
            patch.object(live_api, "_validate_remote_url"),
            patch.object(live_api, "_streamlink_extract", return_value={"is_live": False}),
            patch.object(live_api._record_executor, "submit") as submit,
        ):
            result = TestClient(app).post("/api/live/recordings", json={
                "url": "https://example.com/ended.m3u8", "stream_name": "best",
            })
            self.assertEqual(result.status_code, 422)
            submit.assert_not_called()

    def test_record_worker_writes_stream_and_marks_job_finished(self) -> None:
        class FakeReader:
            def __init__(self) -> None:
                self.chunks = iter((b"live-bytes", b""))

            def read(self, _size):
                return next(self.chunks)

            def close(self) -> None:
                pass

        class FakeStream:
            def open(self):
                return FakeReader()

        class FakeStreamlink:
            def __init__(self) -> None:
                pass

            def set_option(self, _key, _value) -> None:
                pass

            def streams(self, _source):
                return {"best": FakeStream()}

        with TemporaryDirectory() as directory:
            target = Path(directory) / "recording.ts"
            with (
                patch.object(live_api, "Streamlink", FakeStreamlink),
                live_api._recordings_lock,
            ):
                live_api._recordings["test-job"] = {
                    "source": "https://example.com/live",
                    "stream_name": "best",
                    "path": str(target),
                    "status": "queued",
                    "bytes_written": 0,
                    "stop_event": threading.Event(),
                    "reader": None,
                    "updated_at": time.time(),
                }
            with patch.object(live_api, "Streamlink", FakeStreamlink):
                live_api._record_worker("test-job")
            with live_api._recordings_lock:
                job = live_api._recordings.pop("test-job")
            self.assertEqual(job["status"], "finished", job.get("error"))
            self.assertEqual(job["bytes_written"], len(b"live-bytes"))
            self.assertEqual(target.read_bytes(), b"live-bytes")

    def test_completed_recording_file_is_served_and_cleaned(self) -> None:
        app = FastAPI()
        app.include_router(live_api.router)
        with TemporaryDirectory() as directory:
            target = Path(directory) / "recording.ts"
            target.write_bytes(b"recorded-data")
            with live_api._recordings_lock:
                live_api._recordings["download-test"] = {
                    "source": "https://example.com/live",
                    "stream_name": "best",
                    "path": str(target),
                    "status": "stopped",
                    "bytes_written": len(b"recorded-data"),
                    "stop_event": threading.Event(),
                    "reader": None,
                    "updated_at": time.time(),
                }
            client = TestClient(app)
            endpoint = "/api/live/recordings/download-test/file"
            partial = client.get(endpoint, headers={"Range": "bytes=0-2"})
            self.assertEqual((partial.status_code, partial.content), (206, b"rec"))
            self.assertTrue(target.exists())
            response = client.get(endpoint)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"recorded-data")
            self.assertFalse(target.exists())
            with live_api._recordings_lock:
                self.assertNotIn("download-test", live_api._recordings)


if __name__ == "__main__":
    unittest.main()
