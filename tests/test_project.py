"""Independent installation, API and download regression tests. No accounts needed."""
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import cookies, media_api
from backend.ffmpeg import ffmpeg_path
from backend.server import app
from scripts import bootstrap


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_fresh_install_is_local_and_does_not_use_example_credentials(self):
        template = self.tmp / "cookies.example.yaml"
        template.write_text('douyin_cookie: "placeholder"\n', encoding="utf-8")
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(bootstrap, "APP_CONFIG", self.tmp / "app.yaml"),
            patch.object(cookies, "COOKIES_FILE", self.tmp / "cookies.yaml"),
            patch.object(cookies, "COOKIES_EXAMPLE", template),
            patch.object(cookies, "YTDLP_COOKIES", self.tmp / "missing.txt"),
        ):
            self.assertEqual(bootstrap.load_app_config(), ("127.0.0.1", 18111, True))
            self.assertFalse(any(cookies.load_cookies().values()))

    def test_local_preferences_are_preserved(self):
        local = self.tmp / "app.yaml"
        with (
            patch.object(bootstrap, "CONFIG_DIR", self.tmp),
            patch.object(bootstrap, "APP_CONFIG", local),
            patch.dict(os.environ, {}, clear=True),
        ):
            bootstrap.save_app_config("127.0.0.1", 19432, False)
            with patch.dict(os.environ, {"XDOWNLOAD_PORT": "19433"}):
                self.assertEqual(bootstrap.load_app_config(), ("127.0.0.1", 19433, False))
            self.assertEqual(bootstrap.load_app_config(), ("127.0.0.1", 19432, False))

    def test_created_venv_can_import_standard_library_and_pip(self):
        with patch.object(bootstrap, "VENV_DIR", self.tmp / ".venv"):
            exe = bootstrap.ensure_venv()
            subprocess.run([str(exe), "-c", "import encodings, pip, ssl"], check=True)
            self.assertEqual(bootstrap.ensure_venv(), exe)

    def test_ffmpeg_can_decode_locally_generated_audio_and_video(self):
        exe = ffmpeg_path()
        if not exe:
            self.skipTest("No FFmpeg build available for this platform")
        video = self.tmp / "video.mp4"
        audio = self.tmp / "audio.m4a"
        def run(*args):
            subprocess.run([exe, "-nostdin", "-v", "error", "-xerror", *args], check=True, timeout=30)
        run("-f", "lavfi", "-i", "color=size=96x64:rate=5:duration=1", "-c:v", "mpeg4", video)
        run("-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:a", "aac", audio)
        detail = {"title": "sample", "formats": [{"format_id": "demo", "url": video.as_uri(), "audio_url": audio.as_uri()}]}
        with patch.object(media_api, "_bilibili_extract", return_value=detail):
            result = media_api._download_bilibili_dash_file("https://example.org/sample", "demo", self.tmp)
        run("-i", result, "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-")


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(app))
        self.enterContext(patch.object(media_api, "_download_jobs", {}))

    def test_desktop_serves_shared_page_without_account_data(self):
        template = (Path(__file__).resolve().parents[1] / 'web/index.html').read_text(encoding='utf-8')
        for path in ('/', '/index.html'):
            page = self.client.get(path)
            self.assertEqual(page.text, template)
            self.assertNotIn('data-member-id=', page.text)
            self.assertIn('<div class="userbar" hidden>', page.text)
            self.assertIn('<p class="quota-note" hidden>', page.text)
        self.assertEqual(self.client.get('/login.html').status_code, 404)

    def test_health_ui_and_documented_routes(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn('id="mode-live"', response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(self.client.get("/api/health").json()["ffmpeg"], bool(ffmpeg_path()))
        paths = self.client.get("/openapi.json").json()["paths"]
        for route in ("/api/parse", "/api/live/parse", "/api/live/recordings", "/api/download-jobs"):
            schema = paths[route]["post"]["requestBody"]["content"]["application/json"]["schema"]
            self.assertIn("url", schema["required"])

    def test_invalid_input_is_a_client_error(self):
        for route in ("parse", "tkinfo", "ytdlp", "download", "download-jobs", "live/parse"):
            for value in ([], {"url": 12}):
                with self.subTest(route=route, value=value):
                    self.assertEqual(self.client.post("/api/" + route, json=value).status_code, 400)

    def test_partial_download_keeps_file_until_full_transfer(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())) / "job"
        directory.mkdir()
        output = directory / "sample.mp4"
        output.write_bytes(b"0123456789")
        media_api._download_jobs["test"] = {
            "status": "ready", "output": str(output), "directory": str(directory), "updated_at": time.time(),
        }
        path = "/api/download-jobs/test/file"
        partial = self.client.get(path, headers={"Range": "bytes=2-5"})
        self.assertEqual((partial.status_code, partial.content), (206, b"2345"))
        self.assertTrue(output.exists())
        self.assertEqual(self.client.get(path).content, b"0123456789")
        self.assertFalse(directory.exists())
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_task_rejection_cleans_its_directory(self):
        parent = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with (
            patch.object(media_api._download_executor, "submit", side_effect=RuntimeError("closed")),
            patch.object(media_api.tempfile, "tempdir", str(parent)),
        ):
            reply = self.client.post("/api/download-jobs", json={"url": "https://example.org/test.mp4", "format_id": "hd"})
        self.assertEqual(reply.status_code, 503)
        self.assertFalse(media_api._download_jobs)
        self.assertEqual(list(parent.iterdir()), [])
