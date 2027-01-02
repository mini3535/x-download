from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from backend import ffmpeg, live_media as media


def wait_until(predicate, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.025)
    raise AssertionError('Timed out waiting for media worker')


class BlockingReader:
    """Model a live socket whose read AND close can be stuck in third-party code."""

    def __init__(self, payload=b''):
        self.payload = io.BytesIO(payload)
        self.reading = threading.Event()
        self.closing = threading.Event()
        self.release = threading.Event()
        self.closed = threading.Event()
        self.close_count = 0

    def read(self, size):
        if not 0 < size <= 64 * 1024:
            raise AssertionError('Live sources require bounded reads')
        chunk = self.payload.read(size)
        if chunk:
            return chunk
        self.reading.set()
        self.release.wait()
        return b''

    def close(self):
        self.close_count += 1
        self.closing.set()
        self.release.wait()
        self.closed.set()


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_missing_binary_and_stop_before_start_are_nonblocking(self):
        with patch.object(media, 'ffmpeg_path', return_value=None):
            job = media.CaptureJob(lambda: self.fail('source must not open'), self.root).start()
            wait_until(lambda: not job.alive)
        self.assertEqual(job.snapshot()['status'], 'error')
        self.assertIn('FFmpeg', job.snapshot()['error'])
        job.stop()
        job.stop()
        unused = media.CaptureJob(lambda: self.fail('stopped source opened'), self.root)
        unused.stop()
        self.assertIs(unused.start(), unused)
        self.assertFalse(unused.alive)
        self.assertEqual(unused.snapshot()['status'], 'stopped')

    def test_duration_validation_has_no_business_limit(self):
        for seconds in (-1, float('nan'), float('inf')):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                media.CaptureJob(lambda: io.BytesIO(), self.root, segment_seconds=seconds)
        for seconds in (0, 0.001, 10**12):
            job = media.CaptureJob(lambda: io.BytesIO(), self.root, segment_seconds=seconds)
            self.assertEqual(job.segment_seconds, seconds)

    def test_errors_mask_urls_and_standalone_target_secrets(self):
        target = 'rtmps://publisher:p%40ssword@host.invalid/live/unique-stream-key?auth=unique-token'
        source = 'http://reader:read-secret@localhost/private/source.m3u8?token=source-token'
        message = (f'Unable to open {target}; {source}\n'
                   'Authentication failed: unique-stream-key unique-token p@ssword read-secret')
        with patch.object(media, 'ffmpeg_path', return_value='/ffmpeg'), \
                patch.object(media.subprocess, 'Popen', side_effect=OSError(message)):
            job = media.PushJob(source, target).start()
            wait_until(lambda: not job.alive)
        state = job.snapshot()
        self.assertEqual(state['status'], 'error')
        self.assertIn('Unable to open', state['error'])
        for value in ('publisher', 'p%40ssword', 'p@ssword', 'unique-stream-key',
                      'unique-token', 'reader:', 'read-secret', 'source-token'):
            self.assertNotIn(value, json.dumps(state))

    def test_transcoding_prefers_x264_and_uses_native_encoder_options(self):
        for platform, encoders, expected in (
            ('darwin', {'libx264', 'h264_videotoolbox'}, 'libx264'),
            ('win32', {'libx264', 'h264_mf'}, 'libx264'),
            ('linux', {'libx264'}, 'libx264'),
            ('darwin', {'h264_videotoolbox'}, 'h264_videotoolbox'),
            ('win32', {'h264_mf'}, 'h264_mf'),
        ):
            with self.subTest(platform=platform, expected=expected), \
                    patch.object(media.sys, 'platform', platform), \
                    patch.object(media, '_available_encoders', return_value=frozenset(encoders)):
                options = media._codecs(True, '/test/ffmpeg')
                self.assertEqual(options[options.index('-c:v') + 1], expected)
                self.assertEqual('-preset' in options, expected == 'libx264')

    def test_missing_h264_encoder_is_actionable_before_opening_source(self):
        source = self.root / 'silent.mkv'
        source.write_bytes(b'\x1a\x45\xdf\xa3\x80')
        with patch.object(media, 'ffmpeg_path', return_value='/test/ffmpeg'), \
                patch.object(media, '_available_encoders', return_value=frozenset({'aac', 'mpeg4'})):
            for job in (
                media.CaptureJob(lambda: self.fail('source must not open'), self.root,
                                 transcode=True),
                media.PushJob(source, 'rtmp://localhost/live/private-key',
                              transcode=True),
            ):
                job.start()
                wait_until(lambda: not job.alive)
                state = job.snapshot()
                self.assertEqual(state['status'], 'error', state)
                self.assertIn('libx264', state['error'])
                self.assertIn('turn off transcoding', state['error'])
                self.assertNotIn('private-key', state['error'])


class LocalInputTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_signatures_identify_media_independently_of_extension(self):
        packet = b'\x47\x40\x00\x10' + bytes(184)
        cases = (
            ('mp4', b'\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isommp42', 'mov'),
            ('m4a', b'\x00\x00\x00\x10ftypM4A \x00\x00\x00\x00', 'mov'),
            ('quicktime', b'\x00\x00\x00\x08wide\x00\x00\x00\x08moov', 'mov'),
            ('large box', b'\x00\x00\x00\x01ftyp' + (24).to_bytes(8, 'big') + b'qt  \x00\x00\x00\x00', 'mov'),
            ('matroska', b'\x1a\x45\xdf\xa3\x8b\x42\x82\x88matroska', 'matroska'),
            ('webm', b'\x1a\x45\xdf\xa3\x87\x42\x82\x84webm', 'matroska'),
            ('flv', b'FLV\x01\x05\x00\x00\x00\x09\x00\x00\x00\x00', 'flv'),
            ('mpegts', packet * 3, 'mpegts'),
            ('m2ts', (bytes(4) + packet) * 3, 'mpegts'),
            ('rs204', (packet + bytes(16)) * 3, 'mpegts'),
            ('avi', b'RIFF\x04\x00\x00\x00AVI ', 'avi'),
            ('wav', b'RIFF\x04\x00\x00\x00WAVE', 'wav'),
            ('flac', b'fLaC' + bytes(4), 'flac'),
            ('ogg', b'OggS\x00' + bytes(22), 'ogg'),
            ('mp3', b'\xff\xfb\x90\x64', 'mp3'),
            ('aac', b'\xff\xf1\x50\x80\x01\x5f\xfc', 'aac'),
            ('m4v', b'\x00\x00\x01\xb0\x01', 'm4v'),
            ('mpegvideo', b'\x00\x00\x01\xb3' + bytes(8), 'mpegvideo'),
            ('h264', b'\x00\x00\x00\x01\x67\x42\x00', 'h264'),
            ('hevc', b'\x00\x00\x01\x40\x01', 'hevc'),
        )
        for name, payload, expected in cases:
            with self.subTest(container=name):
                path = self.root / 'misleading.mp4'
                path.write_bytes(payload)
                self.assertEqual(media.local_input_format(path), expected)

    def test_unknown_playlists_concat_and_truncated_headers_are_rejected(self):
        for payload in (
            b'', b'ordinary text', b'#EXTM3U\nfile:///etc/passwd\n',
            b'\xef\xbb\xbf  \n#EXTM3U\nhttps://example.invalid/a.ts\n',
            b"ffconcat version 1.0\nfile '/etc/passwd'\n", b'[playlist]\nFile1=file:///etc/passwd',
            b'<MPD><BaseURL>http://example.invalid/</BaseURL></MPD>',
            b'\x00\x00\x00\x04ftyp', b'\x00\x00\x00\x18ftyp',
            b'\x1a\x45\xdf', b'RIFF', b'ID3\x04\x00\x00\x00\x00\x00\x00',
            b'ID3\x04\x00\x00\x80\x00\x00\x00' + bytes(20),
            b'ID3\x04\x00\x00\x00\x00\x00\x00#EXTM3U\nhttp://example.invalid/',
        ):
            with self.subTest(payload=payload):
                path = self.root / 'pretend.mp4'
                path.write_bytes(payload)
                with self.assertRaises(ValueError):
                    media.local_input_format(path)

    def test_reads_are_bounded_even_with_large_id3_artwork(self):
        path = self.root / 'large tag.mp3'
        tag_size = 4 * 1024 * 1024
        sync_size = bytes((tag_size >> shift) & 0x7f for shift in (21, 14, 7, 0))
        with path.open('wb') as stream:
            stream.write(b'ID3\x04\x00\x00' + sync_size)
            stream.seek(10 + tag_size)
            stream.write(b'\xff\xfb\x90\x64' + bytes(413))
        with patch.object(media.os, 'read', wraps=os.read) as read:
            self.assertEqual(media.local_input_format(path), 'mp3')
        self.assertEqual(read.call_count, 2)
        self.assertTrue(all(0 < call.args[1] <= 64 * 1024 for call in read.call_args_list))

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'requires POSIX FIFO')
    def test_non_regular_input_is_rejected_without_blocking_or_reading(self):
        path = self.root / 'pretend.mp4'
        os.mkfifo(path)
        with patch.object(media.os, 'read') as read:
            with self.assertRaisesRegex(ValueError, 'regular file'):
                media.local_input_format(path)
            read.assert_not_called()

    def test_push_forces_safe_file_or_manager_hls_format_before_input(self):
        source = self.root / 'renamed.mp4'
        source.write_bytes(b'\x1a\x45\xdf\xa3\x80')
        playlist = self.root / 'index.M3U8'
        playlist.write_text('#EXTM3U\nsegment.ts\n')
        for path, expected, protocols in (
            (source, 'matroska', 'file,pipe'),
            (playlist, 'hls', 'file,crypto,data'),
        ):
            with self.subTest(path=path), patch.object(media, 'ffmpeg_path', return_value='/ffmpeg'):
                command = media.PushJob(path, 'rtmp://localhost/live/key', loop=True)._command()
                input_args = command[:command.index('-i')]
                self.assertEqual(input_args[input_args.index('-f') + 1], expected)
                self.assertEqual(input_args[input_args.index('-protocol_whitelist') + 1], protocols)
                self.assertIn('-stream_loop', input_args)
                self.assertEqual(command[-1], 'rtmp://localhost/live/key')
        with patch.object(media, 'ffmpeg_path', return_value='/ffmpeg'):
            command = media.PushJob('http://127.0.0.1:8888/trusted/index.m3u8',
                                    'rtmp://localhost/live/key')._command()
        self.assertNotIn('-f', command[:command.index('-i')])
        self.assertNotIn('-protocol_whitelist', command)

    def test_disguised_playlist_never_runs_ffmpeg_or_requests_its_urls(self):
        requests = []

        class Trap(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'not media')

            do_HEAD = do_GET

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Trap)
        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01},
                                  daemon=True)
        worker.start()
        url = f'http://127.0.0.1:{server.server_port}/must-not-be-requested.ts'
        try:
            for payload in (
                f'#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\n{url}\n'.encode(),
                f"ffconcat version 1.0\nfile '{url}'\n".encode(),
                b'#EXTM3U\nfile:///etc/passwd\n',
            ):
                source = self.root / 'fake.mp4'
                source.write_bytes(payload)
                archive = self.root / 'fake.mkv'
                archive.write_bytes(payload)
                with patch.object(media.subprocess, 'Popen', side_effect=AssertionError('FFmpeg must not start')) as spawn, \
                        patch.object(media.subprocess, 'run', side_effect=AssertionError('FFmpeg must not run')) as run:
                    for transcode in (False, True):
                        job = media.PushJob(source, 'rtmp://127.0.0.1/live/private-key',
                                            transcode=transcode).start()
                        wait_until(lambda: not job.alive)
                        state = job.snapshot()
                        self.assertEqual(state['status'], 'error', state)
                        self.assertIn('Unsupported local media container', state['error'])
                        self.assertEqual((state['seconds'], state['bytes_written']), (0, 0))
                        self.assertNotIn('private-key', state['error'])
                    with self.assertRaisesRegex(ValueError, 'Unsupported local media container'):
                        media.finalize_recording(archive)
                    spawn.assert_not_called()
                    run.assert_not_called()
            self.assertEqual(requests, [])
        finally:
            server.shutdown()
            worker.join(timeout=2)
            server.server_close()

    def test_remux_forces_detected_container_and_local_protocols(self):
        source = self.root / 'archive.mkv'
        source.write_bytes(b'\x1a\x45\xdf\xa3\x80')
        with patch.object(media, 'ffmpeg_path', return_value='/ffmpeg'), \
                patch.object(media.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1)) as run:
            self.assertEqual(media.finalize_recording(source), source)
        command = run.call_args.args[0]
        input_args = command[:command.index('-i')]
        self.assertEqual(input_args[input_args.index('-f') + 1], 'matroska')
        self.assertEqual(input_args[input_args.index('-protocol_whitelist') + 1], 'file,pipe')

    def test_file_urls_and_other_protocols_cannot_bypass_local_header_checks(self):
        for source in ('file:///tmp/fake.mp4', 'concat://file:private|http://localhost/',
                       'ftp://localhost/fake.mp4', 'data://not-media'):
            with self.subTest(source=source), \
                    patch.object(media.subprocess, 'Popen') as spawn, \
                    patch.object(media.subprocess, 'run') as run:
                job = media.PushJob(source, 'rtmp://localhost/live/key').start()
                wait_until(lambda: not job.alive)
                state = job.snapshot()
                self.assertEqual(state['status'], 'error', state)
                self.assertIn('Trusted network push sources', state['error'])
                spawn.assert_not_called()
                run.assert_not_called()


@unittest.skipUnless(ffmpeg.ffmpeg_path(), 'FFmpeg or imageio-ffmpeg is required')
class RealMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixtures = tempfile.TemporaryDirectory()
        cls.fixture_root = Path(cls.fixtures.name)
        cls.binary = ffmpeg.ffmpeg_path()
        cls.transport = cls.fixture_root / 'original-silent.ts'
        cls.short = cls.fixture_root / 'short-silent.mkv'
        cls.lossless = cls.fixture_root / 'silent-ffv1.mkv'
        cls.unsupported = cls.fixture_root / 'silent-huffyuv.mkv'
        cls.long = cls.fixture_root / 'long-silent.ts'
        # Only synthetic colors and no audio: no downloaded or copyrighted fixtures.
        for path, codec, duration, extra in (
            (cls.transport, 'libx264', '6.25', ['-g', '12', '-sc_threshold', '0']),
            (cls.short, 'libx264', '0.75', ['-g', '6', '-sc_threshold', '0']),
            (cls.lossless, 'ffv1', '0.75', []),
            (cls.unsupported, 'huffyuv', '0.75', []),
            (cls.long, 'libx264', '20.25', ['-g', '12', '-sc_threshold', '0']),
        ):
            cls.run_ffmpeg('-f', 'lavfi', '-i', 'color=c=blue:s=160x96:r=12',
                           '-t', duration, '-an', '-c:v', codec, '-threads', '1',
                           *extra, str(path))

    @classmethod
    def tearDownClass(cls):
        cls.fixtures.cleanup()

    @classmethod
    def run_ffmpeg(cls, *args):
        result = subprocess.run([cls.binary, '-hide_banner', '-loglevel', 'error', '-nostdin',
                                 *args], capture_output=True, timeout=20)
        if result.returncode:
            raise AssertionError(result.stderr.decode('utf-8', 'replace'))
        return result

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.jobs = []

    def tearDown(self):
        for job in self.jobs:
            job.stop()

    def start(self, job):
        self.jobs.append(job)
        before = time.monotonic()
        self.assertIs(job.start(), job)
        self.assertLess(time.monotonic() - before, 0.5)
        self.assertIs(job.start(), job)
        return job

    def finish(self, job):
        wait_until(lambda: not job.alive, timeout=12)
        state = job.snapshot()
        self.assertEqual(state['status'], 'stopped', state)
        self.assertFalse(state['error'], state)
        return state

    def assert_playable(self, path):
        self.run_ffmpeg('-i', str(path), '-map', '0:v:0', '-f', 'null', '-')

    def listener(self, name='received.flv'):
        # Reserving then releasing a local port avoids an external server or relay service.
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        target = f'rtmp://127.0.0.1:{port}/live/synthetic-test'
        received = self.root / name
        log = self.enterContext(tempfile.TemporaryFile())
        listener = subprocess.Popen(
            [self.binary, '-hide_banner', '-loglevel', 'error', '-nostdin',
             '-listen', '1', '-i', target, '-map', '0:v:0', '-c', 'copy', '-f', 'flv', str(received)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log,
        )

        def cleanup():
            if listener.poll() is None:
                listener.kill()
            listener.wait(timeout=5)

        self.addCleanup(cleanup)
        # A connection probe would consume the listener's only RTMP session.
        time.sleep(0.2)
        self.assertIsNone(listener.poll())
        return target, received, listener

    def test_imageio_binary_fallback_produces_hls_and_closed_mkv_segments(self):
        records = []
        original_which = shutil.which
        ffmpeg.ffmpeg_path.cache_clear()
        try:
            with patch.object(ffmpeg.shutil, 'which',
                              side_effect=lambda value: None if value == 'ffmpeg'
                              else original_which(value)):
                job = self.start(media.CaptureJob(
                    lambda: self.transport.open('rb'), self.root / 'preview 100%',
                    record_dir=self.root / 'archives 100% "quoted"', segment_seconds=0.75,
                    on_segment=lambda path, meta: records.append((path, meta)),
                ))
                state = self.finish(job)
        finally:
            ffmpeg.ffmpeg_path.cache_clear()
        self.assertGreater(state['seconds'], 5)
        self.assertGreater(state['bytes_written'], 0)
        text = job.playlist.read_text()
        self.assertIn('#EXTM3U', text)
        self.assertIn('#EXT-X-ENDLIST', text)
        self.assertGreaterEqual(len(records), 5)
        self.assertEqual(len({path for path, _ in records}), len(records))
        self.assertEqual(set(job.record_dir.glob('*.mkv')),
                         {path for path, _ in records})
        self.assertAlmostEqual(sum(meta['duration'] for _, meta in records), 6.25, delta=0.3)
        for path, meta in records:
            self.assertEqual(meta['bytes'], path.stat().st_size)
            self.assertGreater(meta['duration'], 0)
            self.assert_playable(path)
        self.assert_playable(job.playlist)
        job.stop()
        job.stop()
        self.assertEqual(len(records), len(set(path for path, _ in records)))

    def test_callbacks_happen_live_and_stop_flushes_continuous_archive(self):
        for segment_seconds in (0, 0.75):
            with self.subTest(segment_seconds=segment_seconds):
                root = self.root / str(segment_seconds)
                records = []
                reader = BlockingReader(self.transport.read_bytes())
                self.addCleanup(reader.release.set)
                job = self.start(media.CaptureJob(
                    lambda: reader, root / 'preview', record_dir=root / 'archives',
                    segment_seconds=segment_seconds,
                    on_segment=lambda path, meta: records.append((path, meta)),
                ))
                self.assertTrue(reader.reading.wait(4))
                if segment_seconds:
                    wait_until(lambda: bool(records), timeout=5)
                    self.assertTrue(job.alive)
                before = time.monotonic()
                job.stop()
                self.assertLess(time.monotonic() - before, 4)
                self.assertFalse(job.alive)
                self.assertEqual(job.snapshot()['status'], 'stopped')
                self.assertTrue(reader.closing.wait(1))
                self.assertEqual(reader.close_count, 1)
                self.assertTrue(records, job.snapshot())
                self.assertEqual(len(records), len({p for p, _ in records}))
                if not segment_seconds:
                    self.assertEqual(len(records), 1)
                    self.assertGreater(records[0][1]['duration'], 0)
                for path, meta in records:
                    self.assertEqual(meta['bytes'], path.stat().st_size)
                    self.assert_playable(path)
                self.assert_playable(job.playlist)
                reader.release.set()
                self.assertTrue(reader.closed.wait(1))

    def test_stop_during_blocked_open_closes_reader_once_when_it_arrives(self):
        opening, release_open = threading.Event(), threading.Event()
        reader = BlockingReader()
        self.addCleanup(release_open.set)
        self.addCleanup(reader.release.set)

        def opener():
            opening.set()
            release_open.wait()
            return reader

        job = self.start(media.CaptureJob(opener, self.root / 'preview'))
        self.assertTrue(opening.wait(2))
        self.assertEqual(job.snapshot()['status'], 'starting')
        self.assertEqual(job.snapshot()['seconds'], 0)
        self.assertEqual(job.snapshot()['bytes_written'], 0)
        job.stop()
        self.assertFalse(job.alive)
        self.assertEqual(job.snapshot()['status'], 'stopped')
        release_open.set()
        self.assertTrue(reader.closing.wait(2))
        reader.release.set()
        self.assertTrue(reader.closed.wait(2))
        job.stop()
        self.assertEqual(reader.close_count, 1)

    def test_running_waits_for_media_and_callbacks_can_move_archives_immediately(self):
        allow_media, waiting = threading.Event(), threading.Event()

        class GatedReader(BlockingReader):
            def read(self, size):
                waiting.set()
                allow_media.wait()
                return super().read(size)

        reader = GatedReader(self.transport.read_bytes())
        self.addCleanup(allow_media.set)
        self.addCleanup(reader.release.set)
        library = self.root / 'library'
        library.mkdir()
        records = []

        def archive(path, meta):
            destination = library / path.name
            shutil.move(str(path), destination)
            records.append((destination, meta))

        job = self.start(media.CaptureJob(
            lambda: reader, self.root / 'preview', record_dir=self.root / 'spool',
            segment_seconds=0.75, on_segment=archive,
        ))
        self.assertTrue(waiting.wait(2))
        time.sleep(0.1)
        state = job.snapshot()
        self.assertTrue(job.alive)
        self.assertEqual(state['status'], 'starting', state)
        self.assertEqual((state['seconds'], state['bytes_written']), (0, 0))
        allow_media.set()
        wait_until(lambda: job.snapshot()['status'] == 'running' and bool(records))
        state = job.snapshot()
        self.assertTrue(state['seconds'] > 0 or state['bytes_written'] > 0)
        self.assertTrue(job.alive)
        job.stop()
        self.assertFalse(job.alive)
        self.assertFalse(job.snapshot()['error'], job.snapshot())
        self.assertFalse(list(job.record_dir.glob('*.mkv')))
        self.assertEqual(len(records), len({path for path, _ in records}))
        for path, metadata in records:
            self.assertEqual(path.stat().st_size, metadata['bytes'])
            self.assert_playable(path)
        reader.release.set()
        self.assertTrue(reader.closed.wait(2))

    def test_reader_failure_flushes_received_media_and_reports_masked_error(self):
        class FailingReader(io.BytesIO):
            def read(self, size):
                if not 0 < size <= 64 * 1024:
                    raise AssertionError('Unbounded source read')
                chunk = super().read(min(size, 188 * 7))
                if not chunk:
                    raise OSError('Source lost: https://user:private-password@source.invalid/key?token=hide')
                return chunk

        records = []
        reader = FailingReader(self.transport.read_bytes())
        job = self.start(media.CaptureJob(
            lambda: reader, self.root / 'preview', record_dir=self.root / 'archives',
            on_segment=lambda path, meta: records.append((path, meta)),
        ))
        wait_until(lambda: not job.alive)
        state = job.snapshot()
        self.assertEqual(state['status'], 'error', state)
        self.assertIn('Source lost', state['error'])
        self.assertNotIn('private-password', state['error'])
        self.assertEqual(len(records), 1)
        self.assertGreater(records[0][1]['duration'], 5)
        self.assert_playable(records[0][0])
        self.assert_playable(job.playlist)
        wait_until(lambda: reader.closed)

    def test_monitor_only_hls_uses_a_rolling_window(self):
        job = self.start(media.CaptureJob(lambda: self.long.open('rb'), self.root / 'preview'))
        state = self.finish(job)
        text = job.playlist.read_text()
        segments = [line for line in text.splitlines() if line and not line.startswith('#')]
        self.assertTrue(segments)
        self.assertLess(len(segments), state['seconds'] / 2)
        self.assertLess(len(list(job.directory.glob('*.ts'))), state['seconds'] / 2)
        self.assertFalse(list(self.root.rglob('*.mkv')))
        self.assertGreater(state['bytes_written'], 0)
        self.assert_playable(job.playlist)
        previous = set(job.directory.glob('*.ts'))
        keep = job.directory / 'unrelated.txt'
        keep.write_text('retain unrelated files')
        restarted = self.start(media.CaptureJob(lambda: self.short.open('rb'), job.directory))
        self.finish(restarted)
        self.assertTrue(all(not path.exists() for path in previous))
        self.assertEqual(keep.read_text(), 'retain unrelated files')
        self.assert_playable(restarted.playlist)

    def test_transcode_and_failed_callback_do_not_duplicate_deliveries(self):
        records = []

        def callback(path, metadata):
            records.append(path)
            raise RuntimeError('archive hook failed at https://secret.invalid/?token=hide-me')

        job = self.start(media.CaptureJob(
            lambda: self.lossless.open('rb'), self.root / 'preview',
            record_dir=self.root / 'archives', segment_seconds=0.25,
            on_segment=callback, transcode=True,
        ))
        wait_until(lambda: not job.alive)
        self.assertEqual(job.snapshot()['status'], 'error', job.snapshot())
        self.assertIn('archive hook failed', job.snapshot()['error'])
        self.assertNotIn('hide-me', job.snapshot()['error'])
        self.assertGreaterEqual(len(records), 2)
        self.assertEqual(len(records), len(set(records)))
        self.assert_playable(job.playlist)
        for path in records:
            self.assert_playable(path)
        count = len(records)
        job.stop()
        self.assertEqual(len(records), count)

    def test_looping_transcoded_push_has_real_rtmp_progress_and_stops(self):
        target, received, listener = self.listener()
        job = self.start(media.PushJob(self.lossless, target, loop=True, transcode=True))
        wait_until(lambda: job.snapshot()['seconds'] > 1.6, timeout=10)
        self.assertTrue(job.alive)
        state = job.snapshot()
        self.assertEqual(state['status'], 'running', state)
        self.assertGreater(state['bytes_written'], 0)
        self.assertGreater(state['speed'], 0)
        job.stop()
        job.stop()
        self.assertFalse(job.alive)
        self.assertEqual(job.snapshot()['status'], 'stopped')
        listener.wait(timeout=5)
        self.assert_playable(received)

    def test_copy_push_can_complete_without_realtime_pacing(self):
        target, received, listener = self.listener()
        job = self.start(media.PushJob(self.short, target, realtime=False))
        state = self.finish(job)
        self.assertGreater(state['seconds'], 0)
        self.assertGreater(state['bytes_written'], 0)
        listener.wait(timeout=5)
        self.assert_playable(received)

    def test_magic_selected_demuxers_decode_actual_generated_media(self):
        samples = [(self.short, 'matroska'), (self.transport, 'mpegts')]
        for name, muxer, codec in (
            ('sample.mp4', 'mp4', 'copy'),
            ('sample.mov', 'mov', 'copy'),
            ('sample.flv', 'flv', 'copy'),
            ('sample.avi', 'avi', 'mpeg4'),
            ('sample.m4v', 'm4v', 'mpeg4'),
            ('sample.webm', 'webm', 'libvpx'),
        ):
            path = self.root / name
            self.run_ffmpeg('-i', str(self.short), '-an', '-c:v', codec, '-threads', '1',
                            '-f', muxer, str(path))
            samples.append((path, 'matroska' if muxer == 'webm' else
                            'mov' if muxer == 'mp4' else muxer))
        for name, muxer, codec, expected in (
            ('silence.m4a', 'ipod', 'aac', 'mov'),
            ('silence.mp3', 'mp3', 'libmp3lame', 'mp3'),
            ('silence.aac', 'adts', 'aac', 'aac'),
        ):
            path = self.root / name
            self.run_ffmpeg('-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=mono', '-t', '0.2',
                            '-c:a', codec, '-f', muxer, str(path))
            samples.append((path, expected))
        for path, expected in samples:
            with self.subTest(path=path.name):
                self.assertEqual(media.local_input_format(path), expected)
                self.run_ffmpeg('-f', expected, '-protocol_whitelist', 'file,pipe',
                                '-i', str(path), '-f', 'null', '-')

    def test_local_hls_relative_segments_can_push_with_file_protocol(self):
        capture = self.start(media.CaptureJob(lambda: self.short.open('rb'), self.root / 'preview'))
        self.finish(capture)
        target, received, listener = self.listener('local-hls.flv')
        job = self.start(media.PushJob(capture.playlist, target, realtime=False))
        state = self.finish(job)
        self.assertGreater(state['seconds'], 0)
        self.assertGreater(state['bytes_written'], 0)
        listener.wait(timeout=5)
        self.assert_playable(received)

    @unittest.skipUnless(sys.platform == 'darwin', 'Native macOS encoder test')
    def test_actual_videotoolbox_fallback_transcodes_without_x264_options(self):
        stat = Path(self.binary).stat()
        if 'h264_videotoolbox' not in media._available_encoders(
                self.binary, (stat.st_mtime_ns, stat.st_size)):
            self.skipTest('FFmpeg has no h264_videotoolbox encoder')
        records = []
        with patch.object(media, '_available_encoders',
                          return_value=frozenset({'h264_videotoolbox', 'aac'})):
            job = self.start(media.CaptureJob(
                lambda: self.lossless.open('rb'), self.root / 'preview',
                record_dir=self.root / 'archives', transcode=True,
                on_segment=lambda path, meta: records.append(path),
            ))
            self.finish(job)
        self.assertEqual(len(records), 1)
        self.assert_playable(records[0])
        self.assert_playable(job.playlist)

    def test_real_connection_error_masks_publish_key(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            # Keep the port reserved but not listening, so connection refusal is deterministic.
            target = (f'rtmp://operator:private-password@127.0.0.1:{sock.getsockname()[1]}'
                      '/live/private-stream-key?token=private-token')
            job = self.start(media.PushJob(self.short, target, realtime=False))
            wait_until(lambda: not job.alive)
        state = job.snapshot()
        self.assertEqual(state['status'], 'error', state)
        self.assertTrue(state['error'])
        for secret in ('operator', 'private-password', 'private-stream-key', 'private-token'):
            self.assertNotIn(secret, json.dumps(state))

    def test_finalize_remuxes_supported_codec_and_retains_unsupported_original(self):
        supported = self.root / 'supported.mkv'
        shutil.copyfile(self.short, supported)
        result = media.finalize_recording(supported)
        self.assertEqual(result, supported.with_suffix('.mp4'))
        self.assertTrue(supported.is_file())
        self.assert_playable(result)
        original = supported.read_bytes()
        self.assertEqual(media.finalize_recording(supported), supported)
        self.assertEqual(supported.read_bytes(), original)
        unsupported = self.root / 'unsupported.mkv'
        shutil.copyfile(self.unsupported, unsupported)
        self.assertEqual(media.finalize_recording(unsupported), unsupported)
        self.assertFalse(unsupported.with_suffix('.mp4').exists())
        self.assertFalse(list(self.root.glob('.*.mp4')))
        self.assert_playable(unsupported)


if __name__ == '__main__':
    unittest.main()
