"""Exercise the real installer, GUI and uninstall on an isolated Windows builder."""
from __future__ import annotations

import hashlib
import http.server
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend import __version__


class Sample(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'video/mp4')
        self.send_header('Content-Length', str(len(self.server.sample)))
        self.end_headers()
        self.wfile.write(self.server.sample)

    def log_message(self, *args):
        pass


def exercise(app, data):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env = dict(os.environ, XDOWNLOAD_PORT=str(port), XDOWNLOAD_USER_DATA=str(data))
    url = f'http://127.0.0.1:{port}/'
    log = data / 'x-download.log'
    fetch = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(path):
        with fetch.open(url + path, timeout=8) as response:
            return response.read()

    def run(*args, **kw):
        return subprocess.run(args, env=env, cwd=data, check=True, timeout=60, **kw)

    python = app / 'python/python.exe'
    assert not (app / 'app/config').exists()
    run(python, '-I', '-B', '-X', 'utf8', '-c', '''
import sys, ssl
sys.path.insert(0, sys.argv[1])
from scripts.desktop_runner import prepare_data
prepare_data()
from backend import engines, paths
from backend.ffmpeg import ffmpeg_path
from backend.douk_adapter import _ensure_douk_path
_ensure_douk_path()
from src.interface.detail import Detail
from src.custom import VOLUME
assert VOLUME == paths.DATA_ROOT / 'vendor-volume'
assert engines.yt_dlp.load().YoutubeDL and engines.streamlink.load().Streamlink
assert ssl.create_default_context().get_ca_certs()
assert paths.ROOT.parent / 'bin/ffmpeg.exe' == paths.Path(ffmpeg_path())
''', app / 'app')
    run(python, '-I', '-B', '-X', 'utf8', app / 'app/scripts/desktop_runner.py', '--configure',
        input=b'\n' * 6, stdout=subprocess.DEVNULL)
    prefs = data / 'config/app.yaml'
    original = f'port: {port}\nopen_browser: true\n'.encode()
    prefs.write_bytes(original)
    media = data / 'sample.mp4'
    run(app / 'bin/ffmpeg.exe', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=96x64:r=5:d=1',
        '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo', '-t', '1', '-c:v', 'mpeg4', '-c:a', 'aac', media)
    streams = run(app / 'bin/ffprobe.exe', '-v', 'error', '-show_entries', 'stream=codec_type',
                  '-of', 'csv=p=0', media, capture_output=True, text=True).stdout
    assert sorted(streams.split()) == ['audio', 'video'], streams
    print('Packaged engines, media processing and isolated data OK', flush=True)
    exe = app / 'x-download.exe'
    proc = subprocess.Popen([exe], cwd=data, env=env)
    try:
        until = time.monotonic() + 75
        while time.monotonic() < until:
            assert proc.poll() is None, 'Desktop stopped during startup'
            if log.exists() and 'WebView2 ready' in log.read_text(encoding='utf-8', errors='replace'):
                break
            time.sleep(.25)
        else:
            raise RuntimeError('Timed out waiting for WebView2')
        h = json.loads(get('api/health'))
        assert h['version'] == __version__ and all(h[key] for key in ('ok', 'desktop', 'yt_dlp', 'ffmpeg', 'douk_downloader', 'streamlink'))
        assert b'id="mode-live"' in get('') and len(get('assets/players/hls.min.js')) > 100000
        run(exe)
        assert proc.poll() is None and json.loads(get('api/health'))['ok']
        with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Sample) as server:
            server.sample = media.read_bytes()
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                source = f'http://127.0.0.1:{server.server_port}/sample.mp4'
                assert get('api/stream?download=1&url=' + urllib.parse.quote(source)) == server.sample
            finally:
                server.shutdown()
        print('WebView2 UI, single instance, players and byte-identical download OK', flush=True)
        run('powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
            f'if (-not (Get-Process -Id {proc.pid}).CloseMainWindow()) {{ exit 1 }}')
        assert proc.wait(timeout=20) == 0
        assert prefs.read_bytes() == original
        with socket.socket() as sock:
            sock.settimeout(2)
            assert sock.connect_ex(('127.0.0.1', port)) != 0, 'Local service was not stopped'
        test_save(app, data, env, media.read_bytes())
    except BaseException:
        if log.is_file():
            print(log.read_text(encoding='utf-8', errors='replace')[-1800:])
        raise
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=15)


def test_save(app, data, env, sample):
    # Exercise the installed binary again, after the untouched installation passed.
    # Only the disposable runner's page receives a click fixture, never the installer.
    index = app / 'app/web/index.html'
    original = index.read_bytes()
    saved = data.resolve() / '样例视频.mp4'
    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Sample) as server:
        server.sample = sample
        threading.Thread(target=server.serve_forever, daemon=True).start()
        fixture = '''<script>
            const begin = setInterval(() => {
                if (!document.body.classList.contains('desktop')) return;
                clearInterval(begin);
                document.getElementById('mode-live').click();
                document.getElementById('mode-video').click();
                render({title:'Sample', source:'https://example.org/work', url:'http://127.0.0.1:PORT/sample.mp4'});
                document.getElementById('download-selected').click();
            }, 250);
        </script>'''.replace('PORT', str(server.server_port))
        proc = None
        try:
            index.write_bytes(original.replace(b'</body>', fixture.encode() + b'</body>'))
            proc = subprocess.Popen([app / 'x-download.exe'], cwd=data, env=env)
            from test_save import save_sample
            save_sample(proc, saved)
            until = time.monotonic() + 15
            while time.monotonic() < until and (not saved.is_file() or saved.stat().st_size != len(sample)):
                time.sleep(.2)
            if not saved.is_file():
                print('Test files:', [p.name for p in data.iterdir() if p.is_file()], flush=True)
                for folder in ('Downloads', 'Documents', 'Desktop'):
                    print(folder, [p.name for p in (Path.home() / folder).glob('*.mp4')], flush=True)
            assert saved.read_bytes() == sample
            print('Native save dialog, Unicode filename and exact file contents OK', flush=True)
        finally:
            if proc is not None and proc.poll() is None:
                subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                                f'(Get-Process -Id {proc.pid}).CloseMainWindow()'], timeout=10)
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=10)
            index.write_bytes(original)
            server.shutdown()
        assert proc.returncode == 0


def main(image, stage):
    if os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise RuntimeError('Silent install and uninstall require a disposable GitHub-hosted Windows runner')
    flags = ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART']
    with tempfile.TemporaryDirectory(prefix='xd-') as tmp:
        app = Path(tmp) / 'Apps with spaces/x-download'
        data = Path(tmp) / '用户 数据'
        data.mkdir()
        subprocess.run([image, *flags, '/DIR=' + str(app)], check=True, timeout=180)
        uninstall = app / 'unins000.exe'
        try:
            assert uninstall.is_file(), 'Installer did not use the test directory'
            for src in stage.rglob('*'):
                if src.is_file():
                    for i, path in enumerate((src, app / src.relative_to(stage))):
                        with path.open('rb') as f:
                            digest = hashlib.file_digest(f, 'sha256').digest()
                        if i == 0:
                            expected = digest
                        else:
                            assert digest == expected, path.name
            exercise(app, data)
        finally:
            if uninstall.exists():
                subprocess.run([uninstall, *flags], check=True, timeout=120)
        assert not (app / 'x-download.exe').exists() and (data / 'config/app.yaml').exists()
        print('Silent install, launch, shutdown and uninstall OK')


if __name__ == '__main__':
    main(*map(Path, sys.argv[1:]))
