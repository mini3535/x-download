"""Small-server resource limits and desktop compatibility with local fixtures."""
import asyncio
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient

from backend import engines, live_api as live, media_api as media, wechat
from backend.accounts import AccountError, Accounts
from backend.invite_app import create_app, prune_caches
from backend.sharing import MediaGrants
from scripts import bootstrap

ROOT = Path(__file__).resolve().parents[1]


class StartupTests(unittest.TestCase):
    def test_health_does_not_load_engines_in_either_entry_point(self):
        # Each application initializes its pools when imported in its own process.
        program = '''
import asyncio, sys
sys.path.insert(0, sys.argv[1])
if sys.argv[2] == 'server':
    from backend.invited import app
    expected = (2, 1, 1, 1)
else:
    from backend.server import app
    expected = (4, 2, 3, 2)
from backend import media_api as m, live_api as l, engines
pools = (m._executor, m._download_executor, l._parse_executor, l._record_executor)
assert tuple(p._max_workers for p in pools) == expected
for i in range(2):
    result = asyncio.run(m.health_check())
    assert result['yt_dlp'] and result['streamlink']
    assert 'yt_dlp' not in sys.modules and 'streamlink' not in sys.modules
assert engines.yt_dlp.load().YoutubeDL
assert 'streamlink' not in sys.modules
session = l._new_streamlink_session()
if sys.argv[2] == 'server':
    assert session.get_option('ringbuffer-size') == 4 * 1024**2
l._close_streamlink_session(session)
'''
        for mode in ('server', 'desktop'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                env = {**os.environ, 'XDOWNLOAD_DATA': folder, 'XDOWNLOAD_INVITE_MODE': '0',
                       'XDOWNLOAD_ORIGIN': 'http://127.0.0.1:18113', 'HOME': folder}
                subprocess.run([sys.executable, '-I', '-B', '-c', program, str(ROOT), mode],
                               cwd=folder, env=env, check=True, timeout=30)

    def test_failed_optional_engine_is_reported_and_can_recover(self):
        engine = engines.Engine('optional_missing_media_parser', '测试')
        self.assertFalse(engine.available)
        with patch.object(engines, 'import_module', side_effect=ImportError), self.assertRaises(RuntimeError):
            engine.load()
        self.assertFalse(engine.available)
        with patch.object(engines, 'import_module', return_value=sys):
            self.assertIs(engine.load(), sys)
        self.assertTrue(engine.available)

    def test_admin_commands_skip_hashing_but_missing_user_still_costs_one_hash(self):
        with tempfile.TemporaryDirectory() as folder, patch('backend.accounts.HASHER') as hasher:
            store = Accounts(Path(folder))
            store.issue('member')
            store.list_users()
            store.enable('member', False)
            hasher.hash.assert_not_called()
            with self.assertRaises(AccountError):
                store.authenticate('missing', 'local-test-password')
            hasher.hash.assert_called_once()
            hasher.verify.assert_not_called()

    def test_windows_start_reuses_dependencies_and_update_still_installs(self):
        for choice in ('1', '6'):
            with (
                self.subTest(choice=choice),
                patch.object(bootstrap, 'os', name='nt') as os_module,
                patch.object(bootstrap, 'WINDOWS_SETUP_MARKER', Mock()),
                patch.object(bootstrap, 'VENDOR', Mock()),
                patch.object(sys, 'argv', ['bootstrap.py', '--windows-menu', '--no-browser']),
                patch('builtins.input', return_value=choice),
                patch('builtins.print'),
                patch.object(bootstrap, 'ensure_python'),
                patch.object(bootstrap, 'load_app_config', return_value=('127.0.0.1', 18111, False)),
                patch.object(bootstrap, 'ensure_venv', return_value=sys.executable),
                patch.object(bootstrap, 'ensure_vendor') as vendor,
                patch.object(bootstrap, 'dependency_check', return_value=(True, '')),
                patch.object(bootstrap, 'ensure_dependencies_healthy', return_value=sys.executable),
                patch.object(bootstrap, 'pip_install') as pip,
                patch.object(bootstrap, 'validate_app_import'),
                patch.object(bootstrap, 'start_server') as start,
            ):
                os_module.name = 'nt'
                bootstrap.main()
                start.assert_called_once_with(sys.executable, '127.0.0.1', 18111, False)
                if choice == '6':
                    vendor.assert_called_once_with(update=True)
                    pip.assert_called_once_with(sys.executable)
                else:
                    vendor.assert_not_called()
                    pip.assert_not_called()


class ResourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='1', XDOWNLOAD_DATA=str(self.tmp),
                                    XDOWNLOAD_SPOOL=str(self.tmp / 'spool'), XDOWNLOAD_ORIGIN='http://127.0.0.1:18113'))
        for module, attr in [(media, '_cache'), (media, '_download_jobs'),
                             (live, '_recent_results'), (live, '_recordings')]:
            self.enterContext(patch.object(module, attr, {}))

    def test_expired_cache_and_grants_pruned_even_when_idle(self):
        grants = MediaGrants()
        with patch('time.monotonic', return_value=10):
            media._cache_put('old', 1)
            live._remember_result({'title': 'old'}, 1)
            grants.add(1, 'live', 'https://media.example.org/old', lifetime=100)
            grants.add(2, 'live', 'https://media.example.org/keep', lifetime=900)
        with patch('time.monotonic', return_value=200):
            media._cache_put('new', 2)
            prune_caches(grants)
            self.assertEqual(list(media._cache), ['new'])
            self.assertFalse(live._recent_results)
            self.assertEqual(len(grants.entries), 1)
            self.assertTrue(grants.allows(2, 'live', 'https://media.example.org/keep'))

    def test_parser_cache_sizes_and_replacement(self):
        for i in range(40):
            media._cache_put(str(i), i)
            live._remember_result({'title': str(i)}, 1)
        media._cache_put('39', 'updated')
        self.assertEqual(len(media._cache), 32)
        self.assertEqual(media._cache_get('39'), 'updated')
        self.assertIsNone(media._cache_get('0'))
        self.assertEqual(len(live._recent_results), 16)
        with patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='0'):
            for i in range(70):
                media._cache_put(str(i), i)
            self.assertEqual(len(media._cache), 70)

    def test_metadata_read_is_bounded_only_for_invites(self):
        with patch.object(media, 'MAX_METADATA_BYTES', 8):
            response = io.BytesIO(bytes(64))
            with self.assertRaises(ValueError):
                media._read_metadata(response)
            self.assertEqual(response.tell(), 9)
            self.assertEqual(media._read_metadata(io.BytesIO(bytes(8))), bytes(8))
            with patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='0'):
                self.assertEqual(len(media._read_metadata(io.BytesIO(bytes(64)))), 64)

    def test_feed_limit_applies_without_content_length(self):
        class Feed(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'{"key":'
                yield b'"value"}'

        async def read():
            transport = httpx.MockTransport(lambda req: httpx.Response(200, stream=Feed()))
            async with httpx.AsyncClient(transport=transport) as client:
                return await wechat._feed_json(client, 'GET', 'https://example.org/data')

        with patch.object(wechat, 'MAX_METADATA_BYTES', 8), self.assertRaises(ValueError):
            asyncio.run(read())
        self.assertEqual(asyncio.run(read()), {'key': 'value'})

    def test_cleanup_keeps_completed_files_and_drops_old_failed_jobs(self):
        now = time.time()
        for key, status in [('done', 'ready'), ('failed', 'error'), ('active', 'merging')]:
            media._download_jobs[key] = {'owner': 1, 'status': status, 'updated_at': now - 310}
        for key, size in [('empty', 0), ('partial', 64)]:
            live._recordings[key] = {'owner': 1, 'status': 'error', 'bytes_written': size,
                                     'updated_at': now - 310, 'path': str(self.tmp / key)}
        media._cleanup_download_jobs()
        live._cleanup_recordings()
        self.assertEqual(set(media._download_jobs), {'done', 'active'})
        self.assertEqual(list(live._recordings), ['partial'])

    def test_merge_removes_intermediate_tracks_only_in_job_directory(self):
        folder = self.tmp / 'job'
        folder.mkdir()
        other = self.tmp / 'other'
        other.write_bytes(b'keep')
        for f in ('audio.m4s', 'video.m4s', 'result.mp4'):
            (folder / f).write_bytes(b'file')
        output = folder / 'result.mp4'
        with patch.object(media, '_download_bilibili_dash_file', return_value=output):
            self.assertEqual(media._download_selected_file('https://www.bilibili.com/video/BV1234',
                                                           'bili-dash-10', True, folder), output)
        self.assertEqual(list(folder.iterdir()), [output])
        self.assertEqual(other.read_bytes(), b'keep')

    def test_site_wide_recording_limit_and_background_queue(self):
        app = create_app()
        origin = 'http://127.0.0.1:18113'
        source = 'https://www.bilibili.com/video/BV1234'
        with (TestClient(app, base_url=origin, headers={'Origin': origin}) as client,
              patch.object(app.state.accounts, 'lookup', return_value={'id': 3, 'name': 'member'}),
              patch.object(media._download_executor, 'submit') as submit,
              patch.object(live._record_executor, 'submit') as record):
            app.state.grants.add(3, 'format:demo', source)
            media._download_jobs.update({'one': {'owner': 1, 'status': 'merging'},
                                         'two': {'owner': 2, 'status': 'queued'}})
            self.assertEqual(client.post('/api/download-jobs', json={'url': source, 'format_id': 'demo'}).status_code, 429)
            submit.assert_not_called()
            live._recordings['busy'] = {'owner': 1, 'status': 'recording', 'bytes_written': 64}
            detail = {'source': source, 'formats': [{'stream_name': 'hd', 'recordable': True}]}
            live._remember_result(detail, 3)
            body = {'url': source, 'stream_name': 'hd', 'result_id': detail['result_id']}
            self.assertEqual(client.post('/api/live/recordings', json=body).status_code, 429)
            record.assert_not_called()

    def test_cancelled_builder_reaps_running_output_and_skips_waiting_job(self):
        started, release = threading.Event(), threading.Event()
        folder = self.tmp / 'building'
        folder.mkdir()

        def build():
            started.set()
            release.wait(5)
            file = folder / 'finished'
            file.write_bytes(b'sample')
            return file, folder

        async def scenario(pool):
            queued = Mock()
            first = asyncio.create_task(media._build_temporary_file(build))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                second = asyncio.create_task(media._build_temporary_file(queued))
                await asyncio.sleep(0)
                for task in [first, second]:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                self.assertTrue(folder.is_dir())
            finally:
                release.set()
            await asyncio.get_running_loop().run_in_executor(pool, lambda: None)
            queued.assert_not_called()
            self.assertFalse(folder.exists())

        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(media, '_download_executor', pool):
            asyncio.run(scenario(pool))
