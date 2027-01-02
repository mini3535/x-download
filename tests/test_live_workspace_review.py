"""Review regressions for worker shutdown, revocation and upload cancellation.

Workspace methods, SQLite and upload files are real. Media probing, push jobs
and ingest are local fakes; no FFmpeg, OBS, DNS or network service is needed.
"""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import live_workspace as api


OWNER = 101
WAIT = 3


class BackgroundCall:
    def __init__(self, operation):
        self.value = None
        self.error = None
        self.done = threading.Event()

        def run():
            try:
                self.value = operation()
            except BaseException as exc:
                self.error = exc
            finally:
                self.done.set()

        self.thread = threading.Thread(target=run, daemon=True)

    def result(self):
        if not self.done.wait(WAIT):
            raise AssertionError('Background workspace operation did not finish')
        self.thread.join(timeout=WAIT)
        if self.error is not None:
            raise self.error
        return self.value


class OneMaintenanceTick(threading.Event):
    """Run one maintenance cycle immediately, then use normal stop semantics."""

    def __init__(self):
        super().__init__()
        self.first_wait = True

    def wait(self, timeout=None):
        if self.first_wait:
            self.first_wait = False
            return self.is_set()
        return super().wait(timeout)


class FakePush:
    def __init__(self):
        self.started = threading.Event()
        self.stopped = threading.Event()
        self.alive = False

    def start(self):
        self.alive = True
        self.started.set()
        return self

    def stop(self):
        self.alive = False
        self.stopped.set()

    def snapshot(self):
        return {'status': 'running' if self.alive else 'stopped',
                'seconds': 12.5, 'bytes_written': 4096, 'speed': '1x', 'error': ''}


class LiveWorkspaceReviewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manager = api.LiveWorkspace(self.root, shared_mode=False)
        self.addCleanup(self.manager.store.close)
        self.calls = []
        self.release_events = []
        self.addCleanup(self.finish_workers)
        # Target validation is covered elsewhere; these workers never connect.
        self.enterContext(patch.object(api, 'validate_target', side_effect=lambda url, _shared: url))

    def event(self):
        event = threading.Event()
        self.release_events.append(event)
        return event

    def background(self, operation, *, start=True):
        call = BackgroundCall(operation)
        self.calls.append(call)
        if start:
            call.thread.start()
        return call

    def finish_workers(self):
        self.manager.stopping.set()
        for event in self.release_events:
            event.set()
        for runtime in self.manager.pushes.values():
            runtime['stop'].set()
            if runtime.get('job'):
                runtime['job'].stop()
        for call in self.calls:
            if call.thread.ident is not None:
                call.thread.join(timeout=WAIT)
                self.assertFalse(call.thread.is_alive(), 'Review test leaked a worker')

    def running_push(self):
        job = FakePush()
        factory = self.enterContext(patch.object(self.manager, 'push_factory', return_value=job))
        record = self.manager.store.save('pushes', {
            'source': str(self.root / 'fixture.mp4'), 'url': 'rtmp://relay.invalid/live/dummy',
            'loop': True, 'transcode': False, 'status': 'starting', 'error': '',
        }, OWNER)
        runtime = {'stop': threading.Event(), 'job': None}
        call = self.background(lambda: self.manager._file_push(record, runtime), start=False)
        runtime['thread'] = call.thread
        self.manager.pushes[record['id']] = runtime
        call.thread.start()
        self.assertTrue(job.started.wait(WAIT), 'File push never started')
        return record, runtime, job, factory, call

    def test_shutdown_does_not_restart_ingest_from_inflight_maintenance(self):
        entered, release = self.event(), self.event()
        stop_called = threading.Event()
        starts = []

        class Ingest:
            running = True

            def start(self):
                starts.append(True)
                self.running = True

            def stop(self):
                self.running = False
                stop_called.set()
                release.set()

            def status(self):
                return {'available': True, 'running': self.running}

        def expire():
            entered.set()
            if not release.wait(WAIT):
                raise AssertionError('Maintenance gate was not released')

        ingest = self.manager.ingest = Ingest()
        self.manager.stopping = OneMaintenanceTick()
        with patch.object(self.manager, 'expire_library', side_effect=expire):
            call = self.background(self.manager._maintenance)
            self.manager.maintenance_thread = call.thread
            self.assertTrue(entered.wait(WAIT))
            join = call.thread.join

            def release_and_join(*args, **kwargs):
                # Also permits a correct implementation to join maintenance
                # before stopping ingest, without deadlocking this schedule.
                release.set()
                return join(*args, **kwargs)

            with patch.object(call.thread, 'join', side_effect=release_and_join):
                self.manager.stop()
            call.result()
        self.assertTrue(stop_called.is_set())
        self.assertFalse(ingest.running, 'Maintenance resurrected ingest after shutdown')
        self.assertEqual(starts, [], 'Ingest restarted while the workspace was stopping')

    def upload_delete_race(self, *, probe_fails):
        payload = b'local fixture; media probing is replaced'
        upload_id = self.manager.start_upload(OWNER, {'name': 'fixture.mp4', 'size': len(payload)})['upload_id']
        self.manager.upload_chunk(OWNER, upload_id, 0, payload)
        path = Path(self.manager.store.get('replays', upload_id, OWNER)['path'])
        delete_read, release_delete = self.event(), self.event()
        complete_invoked, probe_entered, release_probe = self.event(), self.event(), self.event()
        original_list = self.manager.store.list

        def pause_delete(collection, owner=None):
            if collection == 'pushes':
                delete_read.set()
                if not release_delete.wait(WAIT):
                    raise AssertionError('Delete gate was not released')
            return original_list(collection, owner)

        def probe(_path):
            probe_entered.set()
            if not release_probe.wait(WAIT):
                raise AssertionError('Probe gate was not released')
            if probe_fails:
                raise ValueError('Fixture decode failed')
            return 2.5

        def complete():
            complete_invoked.set()
            return self.manager.complete_upload(OWNER, upload_id)

        with patch.object(self.manager.store, 'list', side_effect=pause_delete), \
                patch.object(self.manager, '_probe_media', side_effect=probe):
            deletion = self.background(lambda: self.manager.delete_replay(OWNER, upload_id))
            self.assertTrue(delete_read.wait(WAIT), 'Delete did not read the uploading record')
            completion = self.background(complete)
            self.assertTrue(complete_invoked.wait(WAIT))
            # Serializing deletion with completion is valid too. In that case
            # completion cannot enter the probe until deletion is released.
            probe_entered.wait(0.5)
            release_delete.set()
            self.assertTrue(deletion.done.wait(WAIT), 'Delete did not finish')
            release_probe.set()
            self.assertTrue(completion.done.wait(WAIT), 'Completion did not finish')
            if deletion.error is not None:
                # Rejecting a stale delete after validation starts is safe,
                # provided it leaves the file and a complete replay intact.
                self.assertIsInstance(deletion.error, ValueError)
                record = self.manager.store.get('replays', upload_id, OWNER)
                self.assertIsNotNone(record)
                self.assertTrue(path.is_file())
                self.assertEqual(record['path'], str(path))
                self.assertEqual(record['status'], 'upload_error' if probe_fails else 'ready')
            else:
                self.assertEqual(deletion.result(), {'deleted': True})
                self.assertIsNone(self.manager.store.get('replays', upload_id, OWNER),
                                  'Completion recreated a successfully deleted upload')
                self.assertFalse(path.exists())
            if completion.error is not None:
                self.assertIsInstance(completion.error, (LookupError, ValueError))

    def test_successful_upload_completion_cannot_resurrect_deleted_upload(self):
        self.upload_delete_race(probe_fails=False)

    def test_failed_upload_probe_cannot_resurrect_deleted_upload(self):
        self.upload_delete_race(probe_fails=True)

    def test_revoked_owner_stops_running_file_push_without_maintenance(self):
        allowed = threading.Event()
        allowed.set()
        self.manager._owner_check = lambda _owner: allowed.is_set()
        record, _runtime, job, factory, call = self.running_push()
        allowed.clear()
        call.result()
        self.assertTrue(job.stopped.is_set())
        self.assertFalse(job.alive)
        self.assertEqual(factory.call_count, 1, 'Revoked owner started another output')
        self.assertNotIn(self.manager.store.get('pushes', record['id'], OWNER)['status'],
                         {'starting', 'running', 'reconnecting'})

    def assert_authorization_redacted(self, scheme, secret):
        for header in (f'Authorization: {scheme} {secret}',
                       f'authorization={scheme.lower()} {secret}',
                       f'Authorization: {scheme} {secret}\r\nX-Request-ID: safe-fixture'):
            with self.subTest(header=header):
                result = api.clean_error(RuntimeError('Upstream rejected request; ' + header))
                self.assertNotIn(secret, result, 'Authorization credential leaked')
                self.assertIn('Upstream rejected request', result)
                if header.endswith('safe-fixture'):
                    self.assertIn('X-Request-ID: safe-fixture', result)

    def test_basic_authorization_credential_is_fully_redacted(self):
        self.assert_authorization_redacted('Basic', 'Zml4dHVyZTpzZWNyZXQ=')

    def test_bearer_authorization_credential_is_fully_redacted(self):
        self.assert_authorization_redacted('Bearer', 'review-fixture-sensitive-token_123')

    def test_shutdown_marks_active_loop_push_interrupted(self):
        record, _runtime, job, _factory, call = self.running_push()
        self.manager.stop()
        call.result()
        saved = self.manager.store.get('pushes', record['id'], OWNER)
        self.assertEqual(saved['status'], 'interrupted')
        self.assertFalse(job.alive)
        self.assertEqual(saved['seconds'], 12.5)

    def test_explicit_user_stop_remains_stopped(self):
        record, _runtime, job, _factory, call = self.running_push()
        self.manager.stop_push(OWNER, record['id'])
        call.result()
        self.assertEqual(self.manager.store.get('pushes', record['id'], OWNER)['status'], 'stopped')
        self.assertFalse(self.manager.stopping.is_set())
        self.assertFalse(job.alive)


if __name__ == '__main__':
    unittest.main()
