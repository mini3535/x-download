"""Owner-scoped streaming uploads, integrity and actual media validation."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from backend import live_workspace as api
from backend.ffmpeg import ffmpeg_path


class UploadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.media_dir = tempfile.TemporaryDirectory()
        cls.media = Path(cls.media_dir.name) / 'silent-original.mp4'
        binary = ffmpeg_path()
        if binary:
            result = subprocess.run([binary, '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
                                     'color=c=navy:size=160x120:rate=10', '-t', '0.6', '-c:v', 'mpeg4', str(cls.media)],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=20)
            cls.media_ok = result.returncode == 0
        else:
            cls.media_ok = False

    @classmethod
    def tearDownClass(cls):
        cls.media_dir.cleanup()

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'XDOWNLOAD_INVITE_MODE': '0'}))
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.manager = api.LiveWorkspace(Path(self.temp), shared_mode=False)
        self.addCleanup(self.manager.store.close)
        app = FastAPI()
        app.state.live_workspace = self.manager
        @app.middleware('http')
        async def owner(request: Request, next_call):
            request.state.member_id = int(request.headers.get('X-Test-Owner', '1'))
            return await next_call(request)
        app.include_router(api.router)
        self.client = self.enterContext(TestClient(app))

    def start(self, name='test.mp4', size=8):
        response = self.client.post('/api/live/uploads', json={'name': name, 'size': size})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['data']

    def test_large_total_is_allowed_and_never_preallocated(self):
        upload = self.start(size=8 * 1024 ** 3)
        status = self.client.get('/api/live/uploads/' + upload['upload_id']).json()['data']
        self.assertEqual(status['offset'], 0)
        record = self.manager.store.get('replays', upload['upload_id'], 1)
        self.assertEqual(Path(record['path']).stat().st_size, 0)

    def test_offset_size_integrity_and_owner_isolation(self):
        upload = self.start()
        endpoint = upload['chunk_url']
        self.assertEqual(self.client.post(endpoint + '?offset=0', content=b'1234').json()['data']['offset'], 4)
        self.assertEqual(self.client.post(endpoint + '?offset=0', content=b'1234').status_code, 422)
        self.assertEqual(self.client.post(endpoint + '?offset=4', content=b'56789').status_code, 422)
        self.assertEqual(self.client.post(endpoint + '?offset=4', content=b'5678', headers={'X-Test-Owner': '2'}).status_code, 404)
        self.assertEqual(self.client.get('/api/live/uploads/' + upload['upload_id'], headers={'X-Test-Owner': '2'}).status_code, 404)
        self.assertEqual(self.client.post(upload['complete_url'], json={}).status_code, 422)
        self.assertEqual(self.client.get('/api/live/uploads/' + upload['upload_id']).json()['data']['offset'], 4)

    def test_chunk_bound_without_total_file_cap(self):
        upload = self.start(size=api.UPLOAD_CHUNK + 20)
        self.assertEqual(self.client.post(upload['chunk_url'], content=b'x' * (api.UPLOAD_CHUNK + 1)).status_code, 413)
        self.assertEqual(self.client.post(upload['chunk_url'], content=b'').status_code, 422)
        self.assertEqual(self.client.get('/api/live/uploads/' + upload['upload_id']).json()['data']['offset'], 0)

    def test_browser_cross_origin_upload_is_rejected(self):
        upload = self.start()
        self.assertEqual(self.client.post(upload['chunk_url'], content=b'1234', headers={'Origin': 'https://other.test'}).status_code, 403)
        self.assertEqual(self.client.get('/api/live/uploads/' + upload['upload_id']).json()['data']['offset'], 0)

    def test_invalid_media_is_not_advertised_as_replay(self):
        if not ffmpeg_path():
            self.skipTest('FFmpeg not installed')
        upload = self.start(size=8)
        self.client.post(upload['chunk_url'], content=b'notmedia')
        response = self.client.post(upload['complete_url'], json={})
        self.assertEqual(response.status_code, 422)
        item = self.manager.store.get('replays', upload['upload_id'], 1)
        self.assertEqual(item['status'], 'upload_error')
        self.assertFalse(self.manager.public_replay(item)['play_url'])

    def test_real_upload_replay_repeated_download_range_and_restart(self):
        if not self.media_ok:
            self.skipTest('FFmpeg fixture unavailable')
        data = self.media.read_bytes()
        upload = self.start(name=self.media.name, size=len(data))
        midpoint = len(data) // 2
        self.client.post(upload['chunk_url'], content=data[:midpoint])
        # Resume from durable file position using a fresh service object.
        restarted = api.LiveWorkspace(Path(self.temp), shared_mode=False)
        self.addCleanup(restarted.store.close)
        self.assertEqual(restarted.upload_status(1, upload['upload_id'])['offset'], midpoint)
        self.client.post(upload['chunk_url'] + '?offset=' + str(midpoint), content=data[midpoint:])
        response = self.client.post(upload['complete_url'], json={})
        self.assertEqual(response.status_code, 200, response.text)
        replay = response.json()['data']
        self.assertEqual(replay['status'], 'ready')
        for _ in range(2):
            self.assertEqual(self.client.get(replay['download_url']).content, data)
        ranged = self.client.get(replay['play_url'], headers={'Range': 'bytes=0-99'})
        self.assertEqual((ranged.status_code, ranged.content), (206, data[:100]))
        self.assertEqual(self.client.post(upload['complete_url'], json={}).json()['data']['id'], replay['id'])
        self.assertEqual(self.client.post('/api/live/replays/' + replay['id'] + '/delete', json={}).status_code, 200)
        self.assertEqual(self.client.get(replay['download_url']).status_code, 404)

    def test_invalid_types_and_non_media_extensions(self):
        for body in ({'name': 'file.txt', 'size': 3}, {'name': 'file.mp4', 'size': 0},
                     {'name': 'file.mp4', 'size': True}, {'name': 1, 'size': 3}, {'name': 'file.mp4', 'size': '3'}):
            self.assertEqual(self.client.post('/api/live/uploads', json=body).status_code, 422)

    def test_disguised_playlists_are_rejected_before_any_decoder_process(self):
        for content in (b'#EXTM3U\n#EXTINF:1,\nhttp://127.0.0.1:9/private\n',
                        b"ffconcat version 1.0\nfile '/private/local-data'\n"):
            with self.subTest(content=content[:12]):
                upload = self.start(name='disguised.mp4', size=len(content))
                self.client.post(upload['chunk_url'], content=content)
                with patch.object(api.subprocess, 'run') as decoder:
                    response = self.client.post(upload['complete_url'], json={})
                self.assertEqual(response.status_code, 422)
                decoder.assert_not_called()
                item = self.manager.store.get('replays', upload['upload_id'], 1)
                self.assertEqual(item['status'], 'upload_error')
                self.assertFalse(self.manager.public_replay(item)['play_url'])


if __name__ == '__main__':
    unittest.main()
