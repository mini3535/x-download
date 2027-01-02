"""Local, bounded-memory FFmpeg workers. Source resolution/reconnection belongs to callers."""
from __future__ import annotations

import csv
import math
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import uuid
from collections import deque
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO, Callable
from urllib.parse import unquote, urlsplit

from backend.ffmpeg import ffmpeg_path


def local_input_format(path: Path) -> str:
    """Choose an allowlisted demuxer from bounded reads of a regular local file.

    File extensions never select the demuxer. This is a container signature check,
    not decode validation; callers must also force this format and restrict input
    protocols. Playlists (including the manager's HLS) are deliberately rejected.
    """
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0)
    descriptor = os.open(Path(path), flags)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('Local media input must be a regular file')
        head = os.read(descriptor, 64 * 1024)
        if head.startswith(b'ID3'):
            # ID3 also precedes AAC. Skip its declared tag without loading large
            # artwork into memory, then identify the actual audio frame header.
            if (len(head) < 10 or head[3] not in (2, 3, 4) or
                    any(value & 0x80 for value in head[6:10])):
                raise ValueError('Invalid local media ID3 header')
            tag_size = 0
            for value in head[6:10]:
                tag_size = (tag_size << 7) | value
            offset = 10 + tag_size + (10 if head[3] == 4 and head[5] & 0x10 else 0)
            if offset >= info.st_size:
                raise ValueError('Local media ID3 tag has no media frames')
            os.lseek(descriptor, offset, os.SEEK_SET)
            head = os.read(descriptor, 64 * 1024)
            tagged_audio = True
        else:
            tagged_audio = False
    finally:
        os.close(descriptor)

    if len(head) >= 7 and head[0] == 0xff:
        # ADTS AAC: layer must be zero and the sampling frequency must be valid.
        if (head[1] & 0xf6 == 0xf0 and (head[2] >> 2) & 0x0f < 13 and
                ((head[3] & 3) << 11 | head[4] << 3 | head[5] >> 5) >= 7):
            return 'aac'
    if (len(head) >= 4 and head[0] == 0xff and head[1] & 0xe0 == 0xe0 and
            (head[1] >> 3) & 3 != 1 and (head[1] >> 1) & 3 != 0 and
            head[2] >> 4 != 15 and (head[2] >> 2) & 3 != 3):
        return 'mp3'

    if not tagged_audio:
        # QuickTime/ISO BMFF may start with padding before ftyp/moov/mdat. Walk
        # only complete leading box headers in the bounded prefix, never payloads.
        offset = 0
        while offset + 8 <= len(head):
            size = int.from_bytes(head[offset:offset + 4], 'big')
            kind = head[offset + 4:offset + 8]
            header_size = 8
            if size == 1:
                if offset + 16 > len(head):
                    break
                size = int.from_bytes(head[offset + 8:offset + 16], 'big')
                header_size = 16
            if size and (size < header_size or offset + size > info.st_size):
                break
            if (kind == b'ftyp' and size >= header_size + 8 and
                    offset + header_size + 8 <= len(head)):
                return 'mov'
            if kind in (b'moov', b'mdat'):
                return 'mov'
            if kind not in (b'free', b'wide', b'skip') or not size:
                break
            offset += size
        if len(head) >= 5 and head.startswith(b'\x1a\x45\xdf\xa3'):
            return 'matroska'
        if (len(head) >= 9 and head[:4] == b'FLV\x01' and not head[4] & 0xfa and
                int.from_bytes(head[5:9], 'big') >= 9):
            return 'flv'
        if len(head) >= 12 and head[:4] in (b'RIFF', b'RF64', b'BW64'):
            if head[8:12] == b'AVI ' and head[:4] == b'RIFF':
                return 'avi'
            if head[8:12] == b'WAVE':
                return 'wav'
        if head.startswith(b'fLaC'):
            return 'flac'
        if head.startswith(b'OggS\x00'):
            return 'ogg'
        for packet_size, offset in ((188, 0), (192, 4), (204, 0)):
            if (len(head) >= offset + 2 * packet_size + 188 and
                    all(head[offset + index * packet_size] == 0x47 for index in range(3))):
                return 'mpegts'
        if head.startswith((b'\x00\x00\x01\xb0', b'\x00\x00\x01\xb5')):
            return 'm4v'
        if head.startswith(b'\x00\x00\x01\xb3'):
            return 'mpegvideo'
        # Annex B elementary streams start with a sequence/parameter-set NAL.
        offset = (4 if head.startswith(b'\x00\x00\x00\x01') else
                  3 if head.startswith(b'\x00\x00\x01') else 0)
        if offset and len(head) >= offset + 2:
            nal = head[offset]
            if nal & 0x80 == 0 and nal & 0x1f in (7, 9):
                return 'h264'
            if nal & 0x81 == 0 and (nal >> 1) & 0x3f in (32, 33, 35) and head[offset + 1] & 7:
                return 'hevc'
    raise ValueError('Unsupported local media container; playlists, concat scripts and unknown formats are not allowed')


def _redactor(*urls: str) -> Callable[[object], str]:
    secrets = set()
    for url in urls:
        try:
            parsed = urlsplit(url)
            if not parsed.scheme or not parsed.netloc:
                continue
            secrets.add(url)
            secrets.update(filter(None, (parsed.username, parsed.password, parsed.fragment)))
            secrets.update(filter(None, parsed.path.split('/')))
            for item in parsed.query.split('&'):
                secrets.add(item.partition('=')[2])
        except ValueError:
            secrets.add(url)
    secrets |= {unquote(value) for value in secrets if value}
    ordered = sorted(filter(None, secrets), key=len, reverse=True)
    secret_pattern = re.compile('|'.join(re.escape(value) for value in ordered)) if ordered else None

    def redact(value: object) -> str:
        text = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', str(value))
        # Mask the entire URL: RTMP paths and otherwise innocuous query names can be keys.
        text = re.sub(r'[a-zA-Z][a-zA-Z0-9+.-]*://[^\s<>]+', '[redacted URL]', text)
        if secret_pattern is not None:
            # One pass also handles short keys without expanding earlier replacements.
            text = secret_pattern.sub('[redacted]', text)
        return re.sub(
            r'(?i)\b(password|token|secret|stream_key|signature|authorization)(\s*[:=]\s*)[^\s,;]+',
            r'\1\2[redacted]', text,
        )

    return redact


def _base_command() -> list[str]:
    binary = ffmpeg_path()
    if not binary:
        raise RuntimeError('FFmpeg is unavailable (install ffmpeg or imageio-ffmpeg)')
    return [binary, '-hide_banner', '-loglevel', 'warning', '-nostats',
            '-progress', 'pipe:1', '-stats_period', '0.2']


@lru_cache(maxsize=16)
def _available_encoders(binary: str, fingerprint: tuple | None) -> frozenset[str]:
    # Cache against the file identity as well as its path so replacing a bundled
    # executable does not leave stale capability information behind.
    try:
        result = subprocess.run(
            [binary, '-hide_banner', '-encoders'], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=5, shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError('Cannot inspect FFmpeg encoders; check the FFmpeg installation') from error
    if result.returncode:
        raise RuntimeError('Cannot inspect FFmpeg encoders; install a working FFmpeg build')
    return frozenset(fields[1] for line in result.stdout.splitlines()
                     if len(fields := line.split()) >= 2 and fields[0].startswith(('V', 'A')))


def _h264_options(binary: str) -> list[str]:
    try:
        stat = Path(binary).stat()
        fingerprint = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        fingerprint = None
    encoders = _available_encoders(binary, fingerprint)
    if 'libx264' in encoders:
        return ['-c:v', 'libx264', '-preset', 'veryfast']
    if sys.platform == 'darwin' and 'h264_videotoolbox' in encoders:
        return ['-c:v', 'h264_videotoolbox', '-allow_sw', '1', '-realtime', '1']
    if sys.platform == 'win32' and 'h264_mf' in encoders:
        return ['-c:v', 'h264_mf']
    native = (' or h264_videotoolbox' if sys.platform == 'darwin' else
              ' or h264_mf' if sys.platform == 'win32' else '')
    raise RuntimeError(
        f'This FFmpeg build has no supported H.264 encoder. Install FFmpeg with libx264{native}, '
        'or turn off transcoding and use a source with compatible codecs.'
    )


def _codecs(transcode: bool, binary: str, keyframe_seconds: float = 2) -> list[str]:
    if not transcode:
        return ['-c', 'copy']
    return _h264_options(binary) + ['-pix_fmt', 'yuv420p',
            '-force_key_frames', f'expr:gte(t,n_forced*{_duration(keyframe_seconds)})',
            '-c:a', 'aac']


def _duration(seconds: float) -> str:
    return format(Decimal(str(seconds)), 'f')


def _close(stream: BinaryIO | None) -> None:
    if stream is not None:
        try:
            stream.close()
        except Exception:
            pass


class _FFmpegJob:
    def __init__(self, *urls: str):
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._done = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = False
        self._process: subprocess.Popen | None = None
        self._status = 'starting'
        self._seconds = 0.0
        self._bytes_written = 0
        self._speed = 0.0
        self._error = ''
        self._stderr: deque[str] = deque(maxlen=24)
        self._redact = _redactor(*urls)
        self._forced = False

    def start(self):
        with self._lock:
            if not self._started:
                self._started = True
                self._thread = threading.Thread(target=self._run, daemon=True,
                                                name=type(self).__name__)
                self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._cancel_input()
        with self._lock:
            thread = self._thread
            if not self._started:
                self._started = True
                self._status = 'stopped'
                self._done.set()
        if thread is not None and thread is not threading.current_thread():
            # Reader/open/close callbacks may be uncooperative; never join their threads.
            thread.join(timeout=9)

    @property
    def alive(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def snapshot(self) -> dict:
        with self._lock:
            return dict(status=self._status, seconds=self._seconds,
                        bytes_written=self._bytes_written, speed=self._speed, error=self._error)

    def _fail(self, error: object) -> None:
        with self._lock:
            if not self._error and not self._done.is_set():
                self._error = self._redact(error)

    def _mark_running(self) -> None:
        # Called while holding _lock. Creating the process is not evidence of media.
        if self._status == 'starting' and (self._seconds > 0 or self._bytes_written > 0):
            self._status = 'running'

    def _command(self) -> list[str]:
        raise NotImplementedError

    def _begin_input(self, process: subprocess.Popen) -> None:
        pass

    def _cancel_input(self) -> None:
        pass

    def _poll_outputs(self) -> None:
        pass

    def _finish_outputs(self) -> None:
        self._poll_outputs()

    def _read_progress(self, stream: BinaryIO) -> None:
        try:
            for raw in iter(lambda: stream.readline(4096), b''):
                key, sep, value = raw.decode('utf-8', 'replace').strip().partition('=')
                if not sep:
                    continue
                try:
                    with self._lock:
                        if key in ('out_time_us', 'out_time_ms'):
                            # FFmpeg's historical out_time_ms field is also in microseconds.
                            seconds = float(value) / 1_000_000
                            if math.isfinite(seconds):
                                self._seconds = max(self._seconds, seconds)
                        elif key == 'out_time':
                            hours, minutes, seconds = map(float, value.split(':'))
                            seconds += hours * 3600 + minutes * 60
                            if math.isfinite(seconds):
                                self._seconds = max(self._seconds, seconds)
                        elif key == 'total_size':
                            self._bytes_written = max(self._bytes_written, int(value))
                        elif key == 'speed':
                            speed = float(value.rstrip('x'))
                            if math.isfinite(speed):
                                self._speed = max(0.0, speed)
                        self._mark_running()
                except (ValueError, OverflowError):
                    continue
        except (OSError, ValueError):
            pass

    def _read_stderr(self, stream: BinaryIO) -> None:
        try:
            while raw := stream.readline(4096):
                # Discard oversized log lines altogether, including credential-bearing tails.
                if len(raw) == 4096 and not raw.endswith(b'\n'):
                    while raw and not raw.endswith(b'\n'):
                        raw = stream.readline(4096)
                    continue
                line = self._redact(raw.decode('utf-8', 'replace').strip())
                if line:
                    with self._lock:
                        self._stderr.append(line)
        except (OSError, ValueError):
            pass

    def _close_stdin(self, process: subprocess.Popen) -> None:
        _close(process.stdin)

    def _shutdown(self, process: subprocess.Popen) -> None:
        self._cancel_input()
        self._close_stdin(process)
        try:
            process.wait(timeout=2.5)
            return
        except subprocess.TimeoutExpired:
            pass
        for action, timeout, forced in (
            (lambda: process.send_signal(signal.SIGINT) if os.name != 'nt'
             else process.terminate(), 2, os.name == 'nt'),
            (process.terminate, 1, os.name == 'nt'), (process.kill, 1, True),
        ):
            try:
                self._forced |= forced
                action()
                process.wait(timeout=timeout)
                return
            except subprocess.TimeoutExpired:
                continue
            except ProcessLookupError:
                return

    def _run(self) -> None:
        process = None
        readers: list[threading.Thread] = []
        try:
            if self._stop.is_set():
                return
            command = self._command()
            if self._stop.is_set():
                return
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, bufsize=0, shell=False)
            with self._lock:
                self._process = process
            for target, stream in ((self._read_progress, process.stdout),
                                   (self._read_stderr, process.stderr)):
                thread = threading.Thread(target=target, args=(stream,), daemon=True)
                readers.append(thread)
                thread.start()
            if not self._stop.is_set():
                self._begin_input(process)
            while process.poll() is None:
                self._poll_outputs()
                if self._stop.wait(0.05):
                    self._shutdown(process)
                    break
            process.wait()
        except Exception as error:
            if not self._stop.is_set():
                self._fail(error)
        finally:
            self._cancel_input()
            if process is not None:
                if process.poll() is None:
                    self._shutdown(process)
                self._close_stdin(process)
                for thread in readers:
                    thread.join(timeout=1)
                _close(process.stdout)
                _close(process.stderr)
            try:
                self._finish_outputs()
            except Exception as error:
                self._fail(error)
            with self._lock:
                if not self._stop.is_set() and process is not None and process.returncode:
                    self._fail('\n'.join(self._stderr) or
                               f'FFmpeg exited with code {process.returncode}')
                self._status = ('stopped' if self._stop.is_set() or not self._error else 'error')
                self._process = None
                self._done.set()


class CaptureJob(_FFmpegJob):
    """Pipe one resolved reader to a rolling local HLS preview and optional MKV archives.

    Copy mode splits on available keyframes. A zero recording duration means a single
    continuous MKV. Only the supervisor delivers callbacks, after each segment closes.
    """

    def __init__(self, open_source: Callable[[], BinaryIO], directory: Path, *,
                 record_dir: Path | None = None, segment_seconds: float = 0,
                 on_segment: Callable[[Path, dict], None] | None = None,
                 transcode: bool = False):
        super().__init__()
        self.segment_seconds = float(segment_seconds)
        if not math.isfinite(self.segment_seconds) or self.segment_seconds < 0:
            raise ValueError('segment_seconds must be finite and nonnegative')
        self.directory = Path(directory).resolve()
        self.record_dir = Path(record_dir).resolve() if record_dir is not None else None
        self._open_source = open_source
        self._on_segment = on_segment
        self._transcode = transcode
        self._session = uuid.uuid4().hex
        self._prefix = f'capture-{self._session}'
        self._csv = self.directory / f'.{self._prefix}.csv'
        self._csv_offset = 0
        self._next_segment = 0
        self._closed_bytes = 0
        self._closed_seconds = 0.0
        self._continuous_published = False
        self._reader_lock = threading.Lock()
        self._reader: BinaryIO | None = None
        self._hls_sizes: dict[Path, int] = {}
        self._hls_bytes = 0

    @property
    def playlist(self) -> Path:
        return self.directory / 'index.m3u8'

    def _record_path(self, index: int = 0) -> Path:
        assert self.record_dir is not None
        suffix = f'-{index:09d}' if self.segment_seconds else ''
        return self.record_dir / f'{self._prefix}{suffix}.mkv'

    def _command(self) -> list[str]:
        command = _base_command()
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        # The caller serializes jobs for this playlist. Reconnects must not accumulate
        # orphaned preview windows, or leave a previous session's playlist visible.
        for path in self.directory.iterdir():
            if (path.name in ('index.m3u8', 'index.m3u8.tmp') or
                re.fullmatch(r'capture-[a-f0-9]{32}-\d+\.ts(?:\.tmp)?', path.name) or
                re.fullmatch(r'\.capture-[a-f0-9]{32}\.csv', path.name)):
                path.unlink(missing_ok=True)
        command += ['-y', '-nostdin', '-fflags', '+genpts+discardcorrupt',
                    '-analyzeduration', '1000000', '-probesize', '4194304', '-i', 'pipe:0']
        mapping = ['-map', '0:v:0?', '-map', '0:a:0?']
        # HLS expands only the basename; the segment muxer expands the full path.
        hls_pattern = str(self.directory) + f'/{self._prefix}-%09d.ts'
        command += mapping + _codecs(self._transcode, command[0]) + [
            '-avoid_negative_ts', 'make_zero', '-f', 'hls', '-hls_time', '2',
            '-hls_list_size', '6', '-hls_delete_threshold', '2',
            '-hls_flags', 'delete_segments+temp_file', '-hls_segment_filename',
            hls_pattern, str(self.playlist),
        ]
        if self.record_dir is not None:
            self.record_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            command += mapping + _codecs(self._transcode, command[0], self.segment_seconds or 2)
            command += ['-avoid_negative_ts', 'make_zero']
            if self.segment_seconds:
                pattern = str(self.record_dir).replace('%', '%%') + f'/{self._prefix}-%09d.mkv'
                command += ['-f', 'segment', '-segment_format', 'matroska',
                            '-segment_format_options', 'cluster_time_limit=1000',
                            '-segment_time', _duration(self.segment_seconds),
                            '-reset_timestamps', '1', '-segment_list_type', 'csv',
                            '-segment_list_size', '0', '-segment_list', str(self._csv), pattern]
            else:
                command += ['-f', 'matroska', '-cluster_time_limit', '1000',
                            str(self._record_path())]
        return command

    def _begin_input(self, process: subprocess.Popen) -> None:
        threading.Thread(target=self._feed, args=(process,), daemon=True,
                         name='CaptureJob-reader').start()

    def _feed(self, process: subprocess.Popen) -> None:
        try:
            reader = self._open_source()
            with self._reader_lock:
                self._reader = reader
            if self._stop.is_set() or self._done.is_set() or process.poll() is not None:
                return
            while not self._stop.is_set() and process.poll() is None:
                chunk = reader.read(64 * 1024)
                if chunk is None:
                    self._stop.wait(0.01)
                    continue
                if not chunk:
                    break
                pending = memoryview(chunk)
                while pending and not self._stop.is_set():
                    size = process.stdin.write(pending)
                    if not size:
                        raise BrokenPipeError('FFmpeg input closed')
                    pending = pending[size:]
        except (BrokenPipeError, OSError, ValueError) as error:
            if not self._stop.is_set() and process.poll() is None:
                self._fail(f'Source reader failed: {error}')
        except Exception as error:
            if not self._stop.is_set() and not self._done.is_set():
                self._fail(f'Source reader failed: {error}')
        finally:
            self._cancel_input()
            self._close_stdin(process)

    def _cancel_input(self) -> None:
        with self._reader_lock:
            reader, self._reader = self._reader, None
        if reader is not None:
            # Some network readers hold a lock in read(), including inside close().
            threading.Thread(target=_close, args=(reader,), daemon=True,
                             name='CaptureJob-close').start()

    def _publish(self, path: Path, duration: float) -> None:
        size = path.stat().st_size
        self._closed_bytes += size
        self._closed_seconds += duration
        if size and self._on_segment is not None:
            try:
                self._on_segment(path, dict(duration=duration, bytes=size, session_id=self._session))
            except Exception as error:
                # Consumption is committed before invoking user code; never redeliver on failure.
                self._fail(f'Segment callback failed: {error}')

    def _read_segments(self) -> None:
        try:
            stream = self._csv.open('rb')
        except FileNotFoundError:
            return
        with stream:
            stream.seek(self._csv_offset)
            while raw := stream.readline():
                if not raw.endswith(b'\n'):
                    break
                row = next(csv.reader([raw.decode('utf-8')]))
                self._csv_offset = stream.tell()
                if len(row) != 3:
                    continue
                name = Path(row[0]).name
                match = re.fullmatch(re.escape(self._prefix) + r'-(\d+)\.mkv', name)
                if match is None:
                    continue
                index = int(match[1])
                if index < self._next_segment:
                    continue
                self._next_segment = index + 1
                duration = max(0.0, float(row[2]) - float(row[1]))
                self._publish(self._record_path(index), duration)

    def _poll_outputs(self) -> None:
        if self.record_dir is not None:
            if self.segment_seconds:
                self._read_segments()
            try:
                active = self._record_path(self._next_segment).stat().st_size
            except FileNotFoundError:
                active = 0
            size = self._closed_bytes + active
        else:
            # Only the rolling HLS window is inspected; no growing in-memory file registry.
            sizes = {}
            for path in self.directory.glob(f'{self._prefix}-*.ts*'):
                try:
                    size = path.stat().st_size
                except FileNotFoundError:
                    continue
                # A .tmp -> .ts rename must not count the same bytes twice.
                key = path.with_suffix('') if path.suffix == '.tmp' else path
                sizes[key] = max(sizes.get(key, 0), size)
            self._hls_bytes += sum(max(0, size - self._hls_sizes.get(path, 0))
                                   for path, size in sizes.items())
            self._hls_sizes = sizes
            size = self._hls_bytes
        with self._lock:
            self._bytes_written = max(self._bytes_written, size)
            self._mark_running()

    def _finish_outputs(self) -> None:
        self._poll_outputs()
        if self.record_dir is not None and not self._forced:
            path = self._record_path(self._next_segment)
            if path.is_file() and not self._continuous_published:
                self._continuous_published = True
                self._publish(path, max(0.0, self._seconds - self._closed_seconds))
        self._csv.unlink(missing_ok=True)
        if not self._stop.is_set() and self._process is not None and self._process.returncode == 0:
            if not self.playlist.is_file() or self._prefix not in self.playlist.read_text():
                self._fail('FFmpeg did not produce a local HLS playlist')


class PushJob(_FFmpegJob):
    """Publish a trusted file/HLS/ingest to a manager-validated RTMP(S) target."""

    def __init__(self, source: Path | str, target: str, *, loop: bool = False,
                 transcode: bool = False, realtime: bool = True):
        super().__init__(str(source), target)
        self.source = str(source) if '://' in str(source) else str(Path(source).resolve())
        self.target = target
        self.loop = loop
        self.transcode = transcode
        self.realtime = realtime

    def _command(self) -> list[str]:
        if urlsplit(self.target).scheme.lower() not in ('rtmp', 'rtmps'):
            raise ValueError('Push target must use RTMP or RTMPS')
        input_options = []
        if '://' in self.source:
            if urlsplit(self.source).scheme.lower() not in ('http', 'https', 'rtmp', 'rtmps'):
                raise ValueError('Trusted network push sources must use HTTP(S) or RTMP(S)')
        else:
            source = Path(self.source)
            if source.suffix.lower() == '.m3u8':
                # Only manager-generated HLS belongs here; uploads must pass
                # local_input_format first, which rejects every playlist.
                input_options = ['-f', 'hls', '-protocol_whitelist', 'file,crypto,data']
            else:
                input_options = ['-f', local_input_format(source),
                                 '-protocol_whitelist', 'file,pipe']
        command = _base_command()
        if self.loop:
            command += ['-stream_loop', '-1']
        if self.realtime:
            command += ['-re']
        command += input_options + ['-i', self.source, '-map', '0:v:0?', '-map', '0:a:0?']
        return command + _codecs(self.transcode, command[0]) + [
            '-f', 'flv', '-flvflags', 'no_duration_filesize', self.target,
        ]

    def _close_stdin(self, process: subprocess.Popen) -> None:
        if process.stdin is not None and not process.stdin.closed:
            try:
                process.stdin.write(b'q\n')
            except (OSError, ValueError):
                pass
        super()._close_stdin(process)


def finalize_recording(path: Path) -> Path:
    """Optionally copy-remux a closed MKV to MP4, retaining the original on all outcomes.

    Unsupported codecs and existing destinations leave the MKV in use. Unknown
    container signatures are rejected before invoking FFmpeg. The temporary output
    is published without overwriting a file produced by another worker.
    """
    path = Path(path).resolve()
    if path.suffix.lower() != '.mkv' or not path.is_file():
        return path
    destination = path.with_suffix('.mp4')
    input_format = local_input_format(path)
    binary = ffmpeg_path()
    if not binary or destination.exists():
        return path
    temporary = path.with_name(f'.{path.stem}-{uuid.uuid4().hex}.mp4')
    try:
        result = subprocess.run(
            [binary, '-hide_banner', '-loglevel', 'error', '-nostdin',
             '-f', input_format, '-protocol_whitelist', 'file,pipe', '-i', str(path),
             '-map', '0:v:0?', '-map', '0:a:0?', '-c', 'copy', '-movflags', '+faststart',
             '-f', 'mp4', str(temporary)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            shell=False,
        )
        if result.returncode == 0 and temporary.stat().st_size:
            os.link(temporary, destination)
            return destination
    except OSError:
        pass
    finally:
        temporary.unlink(missing_ok=True)
    return path
