"""Transfer complete direct videos through the same task API as split streams."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import media_api as media
from backend.server import app

SOURCE = 'https://example.org/work'


class Origin(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.received.append(self.path)
        if self.server.require_cookie and self.headers.get('Cookie') != self.server.require_cookie:
            self.send_error(401)
            return
        code, body, mime, extra = self.server.reply(self.path)
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body) + extra))
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def log_message(self, *args):
        pass


class DirectDownloadTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.server = self.enterContext(ThreadingHTTPServer(('127.0.0.1', 0), Origin))
        self.server.received = []
        self.server.require_cookie = None
        self.server.reply = lambda path: (200, path.encode() * 40000, 'video/mp4', 0)
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        worker = threading.Thread(target=self.server.serve_forever, args=(.01,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.server.shutdown)
        self.enterContext(patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='0', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1'))
        self.enterContext(patch.object(media, '_cache', {}))
        self.enterContext(patch.object(media, '_download_jobs', {}))
        self.client = self.enterContext(TestClient(app))
        self.details = [self.detail('/old'), self.detail('/new')]
        self.extract = self.enterContext(patch.object(media, '_parse_url', side_effect=self.details))

    def detail(self, path, *, height=720, selector='direct-sd'):
        url = self.base + path
        return dict(source=SOURCE, title='所选视频 🎬', url=url, formats=[
            dict(url=url, format_id=selector, width=height * 16 // 9, height=height, ext='mp4', vcodec='h264')])

    def start(self, **overrides):
        parsed = self.client.post('/api/parse', json={'url': SOURCE})
        self.assertEqual(parsed.status_code, 200, parsed.text)
        payload = dict(url=SOURCE, media_url=self.details[0]['url'], title='所选视频 🎬', merge_audio=False, **overrides)
        reply = self.client.post('/api/download-jobs', json=payload)
        self.assertEqual(reply.status_code, 202, reply.text)
        route = '/api/download-jobs/' + reply.json()['job_id']
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = self.client.get(route).json()
            if job['status'] in {'ready', 'error'}:
                return route, job
            time.sleep(.01)
        self.fail('download task did not finish')

    def test_direct_choice_downloads_exact_bytes_without_a_format_id(self):
        _, job = self.start()
        self.assertEqual(job['status'], 'ready', job)
        saved = self.client.get(job['download_url'])
        self.assertEqual(saved.content, b'/old' * 40000)
        self.assertEqual(job['filename'], '所选视频 🎬.mp4')
        self.assertEqual(job['downloaded_bytes'], len(saved.content))
        self.extract.assert_awaited_once_with(SOURCE)

    def test_desktop_direct_download_uses_domain_scoped_cookie_jar(self):
        cookiefile = self.work / 'cookies.txt'
        cookiefile.write_text('''# Netscape HTTP Cookie File
127.0.0.1	FALSE	/	FALSE	0	session	test-value
''')
        self.server.require_cookie = 'session=test-value'
        with patch.object(media, 'ytdlp_cookiefile', return_value=str(cookiefile)):
            _, job = self.start()
        self.assertEqual(job['status'], 'ready', job)
        self.assertEqual(self.client.get(job['download_url']).content, b'/old' * 40000)

    def test_expired_address_refreshes_once_and_preserves_the_selected_quality(self):
        self.server.reply = lambda path: (403, b'no', 'text/html', 0) if path == '/old' else (200, b'new-bytes', 'video/mp4', 0)
        _, job = self.start(format_id='direct-sd')
        self.assertEqual(job['status'], 'ready', job)
        self.assertTrue(job['refreshed'])
        self.assertEqual(self.client.get(job['download_url']).content, b'new-bytes')
        self.assertEqual(self.server.received, ['/old', '/new'])
        self.assertEqual(self.extract.await_count, 2)

    def test_incomplete_transfer_restarts_once_without_mixing_bytes(self):
        self.server.reply = lambda path: (200, b'A' * 65536, 'video/mp4', 10) if len(self.server.received) == 1 else (200, b'B' * 70000, 'video/mp4', 0)
        _, job = self.start()
        self.assertEqual(job['status'], 'ready', job)
        self.assertEqual(self.client.get(job['download_url']).content, b'B' * 70000)
        self.assertEqual(self.server.received, ['/old', '/old'])
        self.extract.assert_awaited_once()

    def test_permanent_truncation_never_publishes_a_ready_file(self):
        self.server.reply = lambda path: (200, b'partial', 'video/mp4', 100)
        route, job = self.start()
        self.assertEqual(job['status'], 'error', job)
        self.assertEqual(job['error_code'], 'media_network')
        self.assertEqual(len(self.server.received), 2)
        self.assertEqual(self.client.get(route + '/file').status_code, 409)

    def test_http_200_error_page_is_never_saved_as_video(self):
        self.server.reply = lambda path: (200, b'<html>login</html>', 'text/html', 0)
        _, job = self.start()
        self.assertEqual(job['status'], 'error', job)
        self.assertFalse(job.get('download_url'))
        self.assertEqual(len(self.server.received), 1)
        legacy = self.client.get('/api/stream', params={'url': self.base + '/old', 'download': 1})
        self.assertEqual(legacy.status_code, 415)
        self.assertNotIn('login</html>', legacy.text)

    def test_refresh_does_not_silently_change_resolution(self):
        self.details[1] = self.detail('/new', height=360)
        self.server.reply = lambda path: (403, b'no', 'text/html', 0)
        _, job = self.start(format_id='direct-sd')
        self.assertEqual(job['status'], 'error', job)
        self.assertEqual(self.server.received, ['/old'])
        self.assertEqual(job['error_code'], 'media_unavailable')

    def test_authentication_and_rate_limits_do_not_start_another_request(self):
        for code in (401, 429):
            with self.subTest(code=code):
                media._cache.clear()
                self.extract.side_effect = self.details
                self.server.received.clear()
                self.server.reply = lambda path: (code, b'no', 'text/html', 0)
                _, job = self.start()
                self.assertEqual(job['status'], 'error', job)
                self.assertEqual(self.server.received, ['/old'])
