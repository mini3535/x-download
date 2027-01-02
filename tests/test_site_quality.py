"""Exercise the website with the real Douyin extractor and synthetic media."""
from io import BytesIO
from zipfile import ZipFile
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import quote, urlsplit
from urllib.request import build_opener, ProxyHandler

from fastapi.testclient import TestClient
from yt_dlp.extractor.tiktok import DouyinIE

from backend import live_api as live, media_api as media
from backend.invite_app import create_app


ORIGIN = 'http://127.0.0.1:18113'
ID = '1234567890123456789'
SOURCE = 'https://www.douyin.com/video/' + ID
PASSWORD = 'password-for-isolated-test'
TITLE = '合成测试 🎬'


def attachment(name):
    return "filename*=UTF-8''" + quote(name)


class Sample(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path not in self.server.tracks:
            self.send_error(404)
            return
        data = self.server.tracks[path]
        match = re.fullmatch(r'bytes=(\d+)-(\d*)', self.headers.get('Range', ''))
        start, end = (int(match[1]), int(match[2] or len(data))) if match else (0, len(data))
        end = min(end, len(data) - 1)
        if start > end:
            self.send_error(416)
            return
        chunk = data[start:end + 1]
        self.send_response(206 if match else 200)
        if match:
            self.send_header('Content-Range', f'bytes {start}-{end}/{len(data)}')
        self.send_header('Content-Length', str(len(chunk)))
        mime = {'.m4a': 'audio/mp4', '.m3u8': 'application/vnd.apple.mpegurl', '.ts': 'video/mp2t'}
        self.send_header('Content-Type', mime.get(Path(path).suffix, self.server.mime.get(path, 'video/mp4')))
        self.end_headers()
        self.wfile.write(chunk)

    def log_message(self, *args):
        pass


@contextmanager
def sample_server():
    with ThreadingHTTPServer(('127.0.0.1', 0), Sample) as server:
        server.tracks = {}
        server.mime = {}
        worker = threading.Thread(target=server.serve_forever, args=(.03,), daemon=True)
        worker.start()
        try:
            yield server, f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            worker.join()


def video_detail(base, *, single=False):
    def addr(path, key=''):
        return {'url_list': [base + path], 'url_key': key}

    video = {'width': 1280, 'height': 720, 'play_addr': addr('/sd.mp4'), 'duration': 1000}
    if not single:
        video['bit_rate'] = [
            {'play_addr': addr('/hd.mp4', 'vtest_h264_1080p_2600000'), 'FPS': 30},
            {'play_addr': addr('/alt.mp4', 'vtest_h264_1080p_2000000'), 'FPS': 24},
            {'play_addr': addr('/unsupported.mp4', 'vtest_bytevc2_2160p_2600000')},
            {'play_addr': addr('/fixture-music-test.m4a')},
        ]
    return {'aweme_detail': {'aweme_id': ID, 'desc': TITLE, 'video': video}}


class SiteQualityTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.server, self.base = self.enterContext(sample_server())
        self.enterContext(patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='1', XDOWNLOAD_ORIGIN=ORIGIN,
                                     XDOWNLOAD_DATA=str(self.work), XDOWNLOAD_SPOOL=str(self.work / 'cache'),
                                     NO_PROXY='127.0.0.1', no_proxy='127.0.0.1'))
        self.enterContext(patch.object(media, '_cache', {}))
        self.enterContext(patch.object(media, '_download_jobs', {}))
        self.enterContext(patch.object(media, 'DOUK_VENDOR', self.work / 'absent'))
        self.enterContext(patch.object(media, '_douk_parse', side_effect=AssertionError('unexpected DouK')))
        self.variant = video_detail(self.base)

        def fixture(extractor, endpoint, video_id, *args, **kwargs):
            self.assertEqual(endpoint, 'https://www.douyin.com/aweme/v1/web/aweme/detail/')
            self.assertEqual(video_id, ID)
            return self.variant

        self.enterContext(patch.object(DouyinIE, '_download_json', fixture))
        # Only the upstream transport is substituted. The regular media grants,
        # range forwarding, headers, and response limits are still exercised.
        def open_sample(req, *args, **kwargs):
            self.assertTrue(req.full_url.startswith(self.base + '/'))
            return build_opener(ProxyHandler({})).open(req, *args, **kwargs)

        self.enterContext(patch.object(media, '_safe_urlopen', side_effect=open_sample))
        app = create_app()
        self.client = self.enterContext(TestClient(app, base_url=ORIGIN, headers={'Origin': ORIGIN}))
        login = self.client.post('/api/auth/activate', json={
            'name': 'tester', 'token': app.state.accounts.issue('tester'), 'password': PASSWORD})
        self.assertEqual(login.status_code, 200, login.text)

    def parse(self):
        reply = self.client.post('/api/parse', json={'url': SOURCE, 'refresh': True})
        self.assertEqual(reply.status_code, 200, reply.text)
        return reply.json()['data']

    def test_highest_usable_default_and_a_lower_selected_transfer(self):
        data = self.parse()
        self.assertEqual(data['url'], self.base + '/hd.mp4')
        self.assertEqual([urlsplit(row['url']).path for row in data['formats']], ['/hd.mp4', '/alt.mp4', '/sd.mp4'])
        self.assertEqual([media._resolution(row) for row in data['formats']], [1080, 1080, 720])
        self.assertEqual(data['formats'][0]['tbr'], 2600)
        for path, body in (('/hd.mp4', b'high-definition'), ('/sd.mp4', b'standard-definition')):
            self.server.tracks[path] = body
            params = {'url': self.base + path}
            preview = self.client.get('/api/stream', params=params, headers={'Range': 'bytes=0-7'})
            self.assertEqual((preview.status_code, preview.content), (206, body[:8]))
            self.assertEqual(preview.headers['content-range'], f'bytes 0-7/{len(body)}')
            download = self.client.get('/api/stream', params={**params, 'download': 1, 'filename': data['title']})
            self.assertEqual(download.content, body)
            self.assertIn(attachment(TITLE + '.mp4'), download.headers['content-disposition'])
        download = self.client.post('/api/download', json={'url': SOURCE})
        self.assertIn(attachment(TITLE + '.mp4'), download.headers['content-disposition'])

    def test_album_and_single_image_share_the_title_and_real_extension(self):
        self.server.tracks.update({'/pic.webp': b'first image', '/photo': b'second image'})
        self.server.mime.update({'/pic.webp': 'application/octet-stream', '/photo': 'image/png'})
        images = [self.base + '/pic.webp', self.base + '/photo']
        detail = {'source': SOURCE, 'title': TITLE, 'images': images}
        with patch.object(media, '_parse_url', return_value=detail), patch.object(media, '_open_track',
                side_effect=lambda request, **kw: build_opener(ProxyHandler({})).open(request, **kw)):
            data = self.parse()
            reply = self.client.get('/api/gallery-download', params={'source': SOURCE, 'title': data['title']})
        self.assertEqual(reply.status_code, 200, reply.text if reply.status_code != 200 else '')
        self.assertIn(attachment(TITLE + '.zip'), reply.headers['content-disposition'])
        with ZipFile(BytesIO(reply.content)) as archive:
            names = [f'01 - {TITLE}.webp', f'02 - {TITLE}.png']
            self.assertEqual(archive.namelist(), names)
            for index, name in enumerate(names):
                item = self.client.get('/api/stream', params={'url': images[index], 'download': 1,
                    'filename': f'{index + 1:02d} - {TITLE}', 'ext': 'jpg'})
                self.assertIn(attachment(name), item.headers['content-disposition'])
                self.assertEqual(item.content, archive.read(name))

    def test_single_version_returns_no_invented_quality(self):
        self.variant = video_detail(self.base, single=True)
        data = self.parse()
        only, = data['formats']
        self.assertEqual(only['url'], data['url'])
        self.assertEqual(media._resolution(only), 720)

    def wait_job(self, reply):
        self.assertEqual(reply.status_code, 202, reply.text)
        route = '/api/download-jobs/' + reply.json()['job_id']
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            job = self.client.get(route).json()
            if job['status'] in {'ready', 'error'}:
                return job
            time.sleep(.02)
        self.fail('download task did not finish')

    def test_direct_job_preserves_choice_and_rejects_unrelated_grants(self):
        self.server.tracks.update({'/sd.mp4': b'selected-standard', '/hd.mp4': b'unselected-high'})
        data = self.parse()
        chosen = next(row for row in data['formats'] if row['url'].endswith('/sd.mp4'))
        body = dict(url=SOURCE, media_url=chosen['url'], format_id=chosen['format_id'], merge_audio=False, title=TITLE)
        bad = self.client.post('/api/download-jobs', json={**body, 'media_url': self.base + '/unparsed.mp4'})
        self.assertEqual(bad.status_code, 403, bad.text)
        bad = self.client.post('/api/download-jobs', json={**body, 'url': SOURCE[:-1] + '8'})
        self.assertEqual(bad.status_code, 403, bad.text)
        job = self.wait_job(self.client.post('/api/download-jobs', json=body))
        self.assertEqual(job['status'], 'ready', job)
        self.assertNotIn(self.base, str(job))
        self.assertEqual(self.client.get(job['download_url']).content, b'selected-standard')
        other = self.client.app.state.accounts.issue('direct_other')
        self.client.post('/api/auth/activate', json={'name': 'direct_other', 'password': PASSWORD, 'token': other})
        self.assertEqual(self.client.post('/api/download-jobs', json=body).status_code, 403)

    def test_direct_job_enforces_server_file_limit(self):
        self.server.tracks['/sd.mp4'] = b'x' * 1025
        data = self.parse()
        chosen = next(row for row in data['formats'] if row['url'].endswith('/sd.mp4'))
        with patch.object(media, 'MAX_FILE_BYTES', 1024):
            job = self.wait_job(self.client.post('/api/download-jobs', json={
                'url': SOURCE, 'media_url': chosen['url'], 'format_id': chosen['format_id']}))
        self.assertEqual((job['status'], job['error_code']), ('error', 'size_limit'))

    def test_hls_job_downloads_all_segments_and_decodes_with_sound(self):
        ffmpeg = media.ffmpeg_path()
        if not ffmpeg:
            self.skipTest('FFmpeg unavailable')
        directory = self.work / 'hls'
        directory.mkdir()
        subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
            'color=c=blue:size=160x90:rate=10:duration=2', '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo',
            '-t', '2', '-c:v', 'libx264', '-preset', 'ultrafast', '-g', '5', '-c:a', 'aac',
            '-f', 'hls', '-hls_time', '0.5', '-hls_playlist_type', 'vod',
            '-hls_segment_filename', str(directory / 'part-%03d.ts'), str(directory / 'index.m3u8')],
            check=True, timeout=20)
        for file in directory.iterdir():
            self.server.tracks['/' + file.name] = file.read_bytes()
        sample = dict(id='hls-test', title=TITLE, extractor='fixture', extractor_key='Fixture',
                      webpage_url=SOURCE, formats=[dict(format_id='hls-test', url=self.base + '/index.m3u8',
                      ext='mp4', protocol='m3u8_native', vcodec='h264', acodec='aac', width=160, height=90)])
        def extract(ydl, url, download=False, **kwargs):
            self.assertEqual(url, SOURCE)
            return ydl.process_ie_result(sample.copy(), download=download)
        with patch.object(media.engines.yt_dlp.load().YoutubeDL, 'extract_info', extract):
            data = self.parse()
            self.assertEqual(data['formats'][0]['delivery'], 'hls')
            job = self.wait_job(self.client.post('/api/download-jobs', json={
                'url': SOURCE, 'format_id': 'hls-test', 'merge_audio': False, 'title': TITLE}))
        self.assertEqual(job['status'], 'ready', job)
        output = self.work / 'hls-saved.mp4'
        output.write_bytes(self.client.get(job['download_url']).content)
        subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-xerror', '-i', str(output),
                        '-map', '0:v:0', '-map', '0:a:0', '-f', 'null', '-'], check=True, timeout=20)

    def test_segmented_video_is_not_offered_as_an_mp4_link(self):
        # One manifest can represent multiple format IDs, and a silent work may
        # have no audio track to merge. It should still be downloadable.
        tracks = [{'url': self.base + '/index.mpd', 'format_id': 'dash-' + str(height),
                   'protocol': 'http_dash_segments', 'height': height, 'acodec': 'none', 'vcodec': 'avc1'}
                  for height in (720, 1080)]
        tracks.extend([{'url': self.base + '/protected', 'has_drm': True, 'height': 2160},
                       {'url': self.base + '/unplayable', 'format_note': 'UNPLAYABLE', 'height': 2160}])
        with patch.object(media.engines.yt_dlp.load().YoutubeDL, 'extract_info', return_value={'title': TITLE, 'formats': tracks}):
            data = self.parse()
            self.assertEqual([row['format_id'] for row in data['formats']], ['dash-1080', 'dash-720'])
            self.assertTrue(all(f['delivery'] == 'segments' and not f['merge_audio'] for f in data['formats']))
            with patch.object(media, '_prepare_ytdlp_download', return_value=media.Response(b'ok')) as download:
                self.assertEqual(self.client.post('/api/download', json={'url': SOURCE}).content, b'ok')
                download.assert_awaited_once_with(SOURCE, 'dash-1080', merge_audio=False, title=TITLE)

    def test_audio_alone_is_not_reported_as_a_video(self):
        self.variant['aweme_detail']['video'] = {'play_addr': {'url_list': [self.base + '/fixture-music-test.m4a']}}
        reply = self.client.post('/api/parse', json={'url': SOURCE})
        self.assertFalse(reply.json()['success'])

    def test_hls_manifest_and_segments_require_the_parsing_account(self):
        url = self.base + '/index.m3u8'
        detail = {'formats': [{'format_id': 'hls-720', 'url': url, 'height': 720, 'acodec': 'aac',
                              'vcodec': 'h264', 'protocol': 'm3u8_native'}]}
        with patch.object(media.engines.yt_dlp.load().YoutubeDL, 'extract_info', return_value=detail):
            item, = self.parse()['formats']
            self.assertEqual(item['delivery'], 'hls')
        body = '#EXTM3U\n#EXTINF:1,\nseg.ts\n#EXT-X-ENDLIST\n'
        with patch.object(live, '_read_manifest', return_value=(body, url)):
            resp = self.client.get('/api/live/manifest', params={'url': url})
            self.assertEqual(resp.status_code, 200)
            segment = resp.text.splitlines()[2]
            self.assertTrue(segment.startswith('/api/live/media?'))
            self.server.tracks['/seg.ts'] = b'video-segment'
            with patch.object(live, '_validate_remote_url'):
                self.assertEqual(self.client.get(segment).content, b'video-segment')
            self.assertEqual(self.client.get('/api/live/manifest', params={'url': self.base + '/other'}).status_code, 403)
            other = self.client.app.state.accounts.issue('second')
            self.assertEqual(self.client.post('/api/auth/activate', json={
                'name': 'second', 'password': PASSWORD, 'token': other}).status_code, 200)
            self.assertEqual(self.client.get('/api/live/manifest', params={'url': url}).status_code, 403)
            self.assertEqual(self.client.get(segment).status_code, 403)

    def test_selected_split_format_uses_ffmpeg_and_preserves_dimensions(self):
        ffmpeg = media.ffmpeg_path()
        if not ffmpeg:
            self.skipTest('FFmpeg unavailable')

        def run(*args):
            return subprocess.run([ffmpeg, '-nostdin', '-v', 'error', *args], timeout=25, check=True,
                                  stdout=subprocess.PIPE).stdout

        video = self.work / 'video.mp4'
        audio = self.work / 'audio.m4a'
        run('-f', 'lavfi', '-i', 'color=c=blue:size=320x240:rate=10:duration=1', '-c:v', 'mpeg4', video)
        run('-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo', '-t', '1', '-c:a', 'aac', audio)
        self.server.tracks.update({'/split.mp4': video.read_bytes(), '/fixture-music-test.m4a': audio.read_bytes()})
        original = DouyinIE._parse_aweme_video_app

        def add_split(extractor, raw):
            detail = original(extractor, raw)
            detail['formats'].append({'url': self.base + '/split.mp4', 'format_id': 'split-test',
                                      'ext': 'mp4', 'vcodec': 'mpeg4', 'acodec': 'none', 'width': 320, 'height': 240})
            return detail

        with patch.object(DouyinIE, '_parse_aweme_video_app', add_split):
            detail = self.parse()
            selected = next(f for f in detail['formats'] if f['format_id'] == 'split-test')
            reply = self.client.post('/api/download-jobs', json={'url': SOURCE, 'format_id': selected['format_id'],
                                                                 'merge_audio': True, 'title': detail['title']})
            self.assertEqual(reply.status_code, 202, reply.text)
            job_url = '/api/download-jobs/' + reply.json()['job_id']
            until = time.monotonic() + 25
            while time.monotonic() < until:
                job = self.client.get(job_url).json()
                if job['status'] in {'ready', 'error'}:
                    break
                time.sleep(.03)
            self.assertEqual(job['status'], 'ready', job)
            self.assertEqual(job['filename'], TITLE + '.mp4')
        merged = self.work / 'selected.mp4'
        download = self.client.get(job_url + '/file')
        self.assertEqual(download.status_code, 200, download.text if download.status_code != 200 else '')
        self.assertIn(attachment(TITLE + '.mp4'), download.headers['content-disposition'])
        merged.write_bytes(download.content)
        run('-i', merged, '-map', '0:v:0', '-map', '0:a:0', '-f', 'null', '-')
        pixels = run('-i', merged, '-map', '0:v:0', '-frames:v', '1', '-pix_fmt', 'gray', '-f', 'rawvideo', '-')
        self.assertEqual(len(pixels), selected['width'] * selected['height'])
