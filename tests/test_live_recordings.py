from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import live_api as api
from backend.live_rooms import RoomUnavailable, Variant


class RecordingTests(unittest.TestCase):
    room = 'https://live.douyin.com/123'
    endpoint = '/api/live/recordings'

    def setUp(self):
        app = FastAPI()
        app.include_router(api.router)
        self.client = self.enterContext(TestClient(app))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(api, '_RECORDINGS_DIR', self.tmp))
        self.enterContext(patch.object(api, '_recent_results', {}))
        self.enterContext(patch.object(api, '_recordings', {}))
        self.enterContext(patch.object(api, '_validate_remote_url'))
        self.submit = self.enterContext(patch.object(api._record_executor, 'submit'))

    def parse(self):
        info = {'variants': [Variant('hd1', 'hls', 'https://a.example/stream.m3u8'),
                             Variant('hd1', 'flv', 'https://b.example/stream.flv')]}
        with patch.object(api, '_room_details', return_value=info):
            detail = self.client.post('/api/live/parse', json={'url': '分享 ' + self.room}).json()['data']
        return {'url': detail['source'], 'result_id': detail['result_id'],
                'stream_name': detail['formats'][1]['stream_name']}

    def test_record_exact_preview_line_without_resolving_again(self):
        body = self.parse()
        with patch.object(api, 'resolve_live') as resolve:
            response = self.client.post(self.endpoint, json={**body, 'target': 'https://wrong.example/wrong.flv'})
            resolve.assert_not_called()
        self.assertEqual(response.status_code, 202)
        data = response.json()['data']
        self.assertEqual(data['quality'], '超清 · FLV')
        self.assertNotIn('example', response.text)
        job = api._recordings[data['job_id']]
        self.assertEqual(job['selected']['url'], 'https://b.example/stream.flv')
        self.assertEqual(job['status'], 'queued')
        self.submit.assert_called_once_with(api._record_worker, data['job_id'])

    def test_expired_unknown_or_wrong_result_is_not_recorded(self):
        body = self.parse()
        for change in ({'url': self.room + '4'}, {'result_id': 'absent'}, {'stream_name': 'other'}):
            res = self.client.post(self.endpoint, json={**body, **change})
            self.assertEqual(res.status_code, 409)
        with patch.object(api.time, 'monotonic', return_value=time.monotonic() + 181):
            self.assertEqual(self.client.post(self.endpoint, json=body).status_code, 409)
        self.submit.assert_not_called()

    def test_two_active_tasks_and_executor_rejection(self):
        body = self.parse()
        self.submit.side_effect = RuntimeError('closed')
        self.assertEqual(self.client.post(self.endpoint, json=body).status_code, 503)
        self.assertFalse(api._recordings)
        self.submit.side_effect = None
        for code in (202, 202, 429):
            self.assertEqual(self.client.post(self.endpoint, json=body).status_code, code)

    def test_room_status_returns_code_and_does_not_fall_through(self):
        with patch.object(api, '_room_details', side_effect=RoomUnavailable('正在轮播', 'replay')), \
             patch.object(api, '_streamlink_extract') as engine:
            res = self.client.post('/api/live/parse', json={'url': self.room})
            self.assertEqual(res.status_code, 422)
            self.assertEqual(res.json()['code'], 'replay')
            engine.assert_not_called()

    def test_plugin_reader_and_single_quality_master(self):
        item = {'url': 'https://cdn.example/live.m3u8', 'protocol': 'hls', 'use_plugin': True}
        job = {'selected': item, 'source': self.room, 'stream_name': 'hd1'}
        plugin = object()
        with patch.object(api, '_get_streams', return_value={'hd1': plugin}):
            self.assertIs(api._record_stream(None, job), plugin)
        item.update(use_plugin=False, engine='web')
        with patch('streamlink.stream.hls.HLSStream.parse_variant_playlist', return_value={'720p': plugin}):
            self.assertIs(api._record_stream(None, job), plugin)

    def run_worker(self, chunks, suffix='flv', *, exists=False):
        path = self.tmp / ('sample.' + suffix)
        if exists:
            path.write_bytes(b'existing file')
        job = api._recordings['demo'] = {
            'status': 'queued', 'bytes_written': 0, 'path': str(path), 'stream_name': 'hd1',
            'stop_event': threading.Event(), 'updated_at': time.time(),
        }
        reader = MagicMock()
        reader.read.side_effect = chunks
        with patch.object(api, '_new_streamlink_session'), patch.object(api, '_record_stream') as lookup:
            lookup.return_value.open.return_value = reader
            api._record_worker('demo')
        reader.close.assert_called_once_with()
        self.assertIsNone(job.get('reader'))
        return api._recording_public('demo')

    def test_broken_stream_still_downloads_received_data(self):
        saved = b'FLV' + bytes(400)
        state = self.run_worker([saved, OSError('network')])
        self.assertEqual(state['status'], 'error')
        self.assertEqual(state['bytes_written'], len(saved))
        self.assertEqual(self.client.get(state['download_url']).content, saved)
        self.assertFalse(list(self.tmp.iterdir()))

    def test_empty_or_incorrect_data_not_offered_as_download(self):
        for raw in [b'', b'<html>error', b'{"error":1}', b'not media']:
            state = self.run_worker([raw])
            self.assertEqual((state['status'], state['download_url']), ('error', ''))
            self.assertFalse(list(self.tmp.iterdir()))

    def test_recording_does_not_replace_or_remove_an_existing_file(self):
        state = self.run_worker([b'FLVpayload'], exists=True)
        self.assertEqual(state['status'], 'error')
        self.assertFalse(state['download_url'])
        self.assertEqual(self.client.get(self.endpoint + '/demo/file').status_code, 409)
        api._recordings['demo']['updated_at'] = 0
        api._cleanup_recordings()
        self.assertEqual((self.tmp / 'sample.flv').read_bytes(), b'existing file')

    def test_fragmented_mp4_is_not_named_as_mpegts(self):
        state = self.run_worker([bytes(4) + b'ftypisom', b''], 'ts')
        self.assertEqual(state['filename'], 'sample.mp4')
        self.assertEqual(state['status'], 'finished')

    def test_repeated_stop_releases_reader_only_once(self):
        reader = MagicMock()
        job = api._recordings['demo'] = {
            'status': 'recording', 'bytes_written': 10, 'path': 'file.flv', 'stream_name': 'hd1',
            'stop_event': threading.Event(), 'updated_at': time.time(), 'reader': reader,
        }
        for _ in range(2):
            self.assertEqual(self.client.post(self.endpoint + '/demo/stop').status_code, 200)
        self.assertTrue(job['stop_event'].is_set())
        reader.close.assert_called_once_with()
