"""Run yt-dlp against an isolated, range-capable fixture, without a platform account."""
import errno
import http.server
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error

from fastapi.testclient import TestClient

from backend import media_api as media
from backend.server import app


SOURCE = 'https://example.org/work'


class Sample(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        name = self.path.split('?', 1)[0]
        data = self.server.tracks[name]
        request = self.headers.get('Range', '')
        match = re.fullmatch(r'bytes=(\d+)-(\d*)', request)
        start, end = (int(match[1]), int(match[2] or len(data))) if match else (0, len(data))
        end = min(end, len(data) - 1)
        self.server.received.append((name, start))
        if status := self.server.reject(name, start):
            self.send_error(status)
            return
        self.send_response(206 if match else 200)
        if match:
            self.send_header('Content-Range', f'bytes {start}-{end}/{len(data)}')
        self.send_header('Content-Length', str(end + 1 - start))
        self.send_header('Content-Type', 'video/mp4')
        self.end_headers()
        self.wfile.write(data[start:end + 1])

    def log_message(self, *args):
        pass


class MediaTransferTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.server = server = self.enterContext(http.server.ThreadingHTTPServer(('127.0.0.1', 0), Sample))
        self.address = f'http://127.0.0.1:{server.server_port}'
        server.tracks = {'/v1': b'A' * 8192, '/v2': b'B' * 8192, '/audio': b'C' * 4062}
        server.received = []
        server.reject = lambda name, start: 403 if name == '/v1' and start else None
        worker = threading.Thread(target=server.serve_forever, args=(.03,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)
        self.enterContext(patch.dict(os.environ, {'NO_PROXY': '127.0.0.1', 'no_proxy': '127.0.0.1'}))
        self.enterContext(patch.object(media, 'ytdlp_cookiefile', return_value=None))
        self.enterContext(patch.object(media, '_download_jobs', {}))
        self.progress = []
        self.calls = []
        self.ids = ['demo', 'demo']
        self.providers = ['Fixture', 'Fixture']
        self.merge = False

        def extract(ydl, url, download=True, **kwargs):
            self.assertEqual(url, SOURCE)
            self.calls.append(ydl.params['format'])
            self.assertTrue(download)
            self.assertFalse(ydl.params['skip_unavailable_fragments'])
            self.assertNotIn('cookiefile', ydl.params)
            version = len(self.calls)
            tracks = [{'format_id': 'hd', 'ext': 'mp4', 'vcodec': 'mpeg4', 'acodec': 'none',
                       'url': f'{self.address}/v{version}?token=do-not-expose',
                       'downloader_options': {'http_chunk_size': 2048}}]
            if self.merge:
                tracks.append({'format_id': 'audio', 'ext': 'm4a', 'vcodec': 'none', 'acodec': 'aac',
                               'url': self.address + '/audio'})
            return ydl.process_ie_result({'id': self.ids[version - 1], 'title': 'test', 'webpage_url': SOURCE,
                                          'extractor': 'fixture', 'extractor_key': self.providers[version - 1],
                                          'formats': tracks}, download=True)

        self.enterContext(patch.object(media.engines.yt_dlp.load().YoutubeDL, 'extract_info', extract))

    def run_job(self):
        directory = self.work / 'task'
        directory.mkdir()
        media._download_jobs['job'] = dict(owner=14, source=SOURCE, format_id='hd', merge_audio=self.merge,
                                            status='queued', directory=str(directory))
        media._run_download_job('job')
        self.assertIsNone(media._public_download_job('job', 42))
        job = media._public_download_job('job', 14)
        self.assertNotIn('token=', json.dumps(job))
        self.assertNotIn(str(directory), json.dumps(job))
        return job

    def test_expired_mid_transfer_reextracts_once_and_does_not_mix_bytes(self):
        for code in (403, 410):
            with self.subTest(code=code):
                self.calls.clear()
                self.progress.clear()
                self.server.received.clear()
                self.server.reject = lambda name, start: code if name == '/v1' and start else None
                result = media._download_ytdlp_file(SOURCE, 'hd', False, self.work, self.progress.append)
                self.assertEqual(self.calls, ['hd', 'hd'])
                self.assertEqual(result.read_bytes(), self.server.tracks['/v2'])
                self.assertEqual(list(self.work.iterdir()), [result])
                self.assertIn(('/v2', 0), self.server.received)
                self.assertTrue(any(s['downloaded_bytes'] > 0 for s in self.progress if 'downloaded_bytes' in s))
                refreshed, = [s for s in self.progress if s.get('refreshed')]
                self.assertEqual(refreshed['downloaded_bytes'], 0)
                result.unlink()

    def test_persistent_denial_stops_and_cleans_failed_task(self):
        self.server.reject = lambda name, start: 403 if start else None
        job = self.run_job()
        self.assertEqual(job['status'], 'error')
        self.assertTrue(job['refreshed'])
        self.assertEqual(job['error_code'], 'media_forbidden')
        self.assertIn('403', job['phase'])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(list(self.work.iterdir()), [])

    def test_initial_403_stops_without_retry(self):
        self.server.reject = lambda name, start: 403
        job = self.run_job()
        self.assertFalse(job['refreshed'])
        self.assertEqual(job['error_code'], 'media_forbidden')
        self.assertEqual(self.calls, ['hd'])
        self.assertEqual(self.server.received, [('/v1', 0)])

    def test_login_required_after_start_does_not_retry(self):
        self.server.reject = lambda name, start: 401 if start else None
        job = self.run_job()
        self.assertEqual(job['error_code'], 'access_required')
        self.assertEqual(len(self.calls), 1)

    def test_refresh_cannot_change_work_identity(self):
        self.ids[1] = 'another-work'
        job = self.run_job()
        self.assertEqual(job['status'], 'error')
        self.assertEqual(job['error_code'], 'media_unavailable')
        self.assertFalse(any(name == '/v2' for name, _ in self.server.received))
        self.assertFalse(list(self.work.iterdir()))

    def test_refresh_cannot_switch_platform_with_same_id(self):
        self.providers[1] = 'Other'
        job = self.run_job()
        self.assertEqual(job['error_code'], 'media_unavailable')
        self.assertFalse(any(name == '/v2' for name, _ in self.server.received))
        self.assertFalse(list(self.work.iterdir()))

    def test_known_oversized_file_is_not_a_platform_denial(self):
        self.server.reject = lambda *args: None
        with patch.object(media, 'shared', return_value=True), patch.object(media, 'MAX_FILE_BYTES', 100):
            job = self.run_job()
        self.assertEqual(job['error_code'], 'size_limit')
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(list(self.work.iterdir()))

    def test_rate_limit_after_partial_download_does_not_reparse(self):
        self.server.reject = lambda name, start: 429 if start else None
        job = self.run_job()
        self.assertEqual(job['error_code'], 'media_rate_limit')
        self.assertFalse(job['refreshed'])
        self.assertEqual(len(self.calls), 1)

    def test_video_only_progress_never_moves_back_or_mentions_a_merge(self):
        self.server.reject = lambda *args: None
        media._download_ytdlp_file(SOURCE, 'hd', False, self.work, self.progress.append)
        values = [event['percent'] for event in self.progress]
        self.assertEqual(values, sorted(values))
        self.assertFalse(any('音频' in event['phase'] for event in self.progress))

    def test_no_partial_track_returned_if_audio_is_missing(self):
        if not media.ffmpeg_path():
            self.skipTest('FFmpeg unavailable')
        self.merge = True
        self.server.reject = lambda name, start: 403 if name == '/audio' else None
        job = self.run_job()
        self.assertEqual(job['status'], 'error')
        self.assertFalse(job['download_url'])
        self.assertFalse(list(self.work.iterdir()))

    def test_real_split_download_and_merge_after_403(self):
        exe = media.ffmpeg_path()
        if not exe:
            self.skipTest('FFmpeg unavailable')
        self.merge = True

        def run(*args):
            subprocess.run([exe, '-nostdin', '-v', 'error', '-xerror', *args], timeout=25, check=True)

        video, audio = self.work / 'video.mp4', self.work / 'audio.m4a'
        run('-f', 'lavfi', '-i', 'color=size=256x144:rate=15:duration=3', '-c:v', 'mpeg4', video)
        run('-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo', '-t', '3', '-c:a', 'aac', audio)
        self.server.tracks['/v2'] = video.read_bytes()
        self.server.tracks['/audio'] = audio.read_bytes()
        job = self.run_job()
        self.assertEqual(job['status'], 'ready', job)
        self.assertEqual(job['percent'], 100)
        self.assertTrue(job['refreshed'])
        output = self.work / 'task' / job['filename']
        self.assertEqual(list(output.parent.iterdir()), [output])
        run('-i', output, '-map', '0:v:0', '-map', '0:a:0', '-f', 'null', '-')


class ErrorTests(unittest.TestCase):
    def test_out_of_space_before_starting_worker(self):
        with (TestClient(app) as client, patch.object(media, '_download_jobs', {}),
              patch.object(media.tempfile, 'mkdtemp', side_effect=OSError(errno.ENOSPC, 'private disk')),
              patch.object(media._download_executor, 'submit') as submit):
            result = client.post('/api/download-jobs', json={'url': SOURCE, 'format_id': 'hd'})
            self.assertEqual(result.status_code, 507)
            self.assertEqual(result.json()['error_code'], 'storage_full')
            self.assertNotIn('private disk', result.text)
            self.assertFalse(media._download_jobs)
            submit.assert_not_called()

    def test_truncated_bilibili_track_never_reaches_merge(self):
        sample = io.BytesIO(b'partial')
        sample.headers = {'Content-Length': '30'}
        detail = {'formats': [{'url': SOURCE, 'audio_url': SOURCE, 'format_id': 'bili-dash-10'}]}
        with (tempfile.TemporaryDirectory() as temp, patch.object(media, 'ffmpeg_path', return_value='ffmpeg'),
              patch.object(media, '_bilibili_extract', return_value=detail),
              patch.object(media, '_open_track', return_value=sample),
              patch.object(media.subprocess, 'run') as merge):
            with self.assertRaises(ConnectionError):
                media._download_bilibili_dash_file(SOURCE, 'bili-dash-10', Path(temp))
            merge.assert_not_called()

    def test_safe_messages(self):
        for message, code in [('HTTP Error 403: Forbidden', 'media_forbidden'),
                              ('HTTP Error 429: Too many requests', 'media_rate_limit'),
                              ('HTTP Error 410: Gone', 'media_unavailable'),
                              ('HTTP Error 401: Unauthorized', 'access_required'),
                              ('HTTP Error 403: Sign in', 'access_required'),
                              ('Requested format is not available', 'media_unavailable'),
                              ('timed out', 'media_network'), ('ffmpeg failure', 'merge_failed'),
                              ('1 GiB', 'size_limit'), ('no space left on device', 'storage_full'),
                              ('other', 'download_failed')]:
            with self.subTest(code=code):
                error = RuntimeError(message + ' https://example.org/file?token=private-data')
                problem = media._download_problem(error)
                self.assertEqual(problem['error_code'], code)
                self.assertNotIn('private-data', json.dumps(problem))
                self.assertNotIn('private-data', media._friendly_error(SOURCE, error))

    def test_parse_reports_http_status_in_chinese(self):
        for code, hint in [(403, '平台拒绝'), (410, '不可用'), (401, '登录'), (429, '限制')]:
            with self.subTest(code=code):
                message = media._friendly_error(SOURCE, f'HTTP Error {code}: rejected')
                self.assertIn(hint, message)
                self.assertNotIn('rejected', message)

    def test_proxy_does_not_echo_remote_body(self):
        error = urllib.error.HTTPError(SOURCE, 403, 'Forbidden', {}, io.BytesIO(b'sensitive body'))
        with TestClient(app) as client, patch.object(media.urllib.request, 'urlopen', side_effect=error):
            reply = client.get('/api/stream', params={'url': SOURCE, 'download': 1})
            self.assertEqual(reply.status_code, 403)
            self.assertEqual(reply.json()['error_code'], 'media_forbidden')
            self.assertNotIn('sensitive', reply.text)

    def test_manual_reparse_ignores_cached_address(self):
        fixtures = [{'url': 'https://example.org/old'}, {'url': 'https://example.org/new'}]
        with (patch.object(media, '_cache', {}), TestClient(app) as client,
              patch.object(media, '_parse_url', side_effect=fixtures) as extract):
            for refresh, expected in [(False, 0), (False, 0), (True, 1), (False, 1)]:
                reply = client.post('/api/parse', json={'url': SOURCE, 'refresh': refresh})
                self.assertEqual(reply.json()['data'], fixtures[expected])
            self.assertEqual(extract.call_count, 2)
