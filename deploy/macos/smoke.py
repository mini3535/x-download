#!/usr/bin/env python3
"""Offline smoke tests for the signed app, including on a mounted read-only DMG."""
from __future__ import annotations

import argparse
import json
import os
import plistlib
from pathlib import Path
import selectors
import socket
import subprocess
from tempfile import TemporaryDirectory
import urllib.request


IMPORTS = '''
import asyncio, platform, ssl, sys
from pathlib import Path
root = Path(sys.argv[1])
assert platform.machine() == sys.argv[2]
sys.path.insert(0, str(root))
from scripts.desktop_runner import prepare_data
prepare_data()
assert ssl.create_default_context().get_ca_certs()
from backend import engines, live_api, paths
from backend.ffmpeg import ffmpeg_path
from backend.douk_adapter import _DouKParameters, _ensure_douk_path
from scripts import bootstrap
_ensure_douk_path()
from src.interface.detail import Detail
from src.interface.template import API
from src.custom import VOLUME
assert VOLUME == paths.DATA_ROOT / 'vendor-volume'
assert paths.CONFIG_DIR == bootstrap.CONFIG_DIR == paths.DATA_ROOT / 'config'
assert live_api._RECORDINGS_DIR == paths.DATA_ROOT / 'download/live'
assert Path(ffmpeg_path()) == root.parent / 'bin/ffmpeg'
assert engines.yt_dlp.load().YoutubeDL
session = live_api._new_streamlink_session()
live_api._close_streamlink_session(session)
async def check():
    params = _DouKParameters('')
    try:
        assert isinstance(Detail(params, detail_id='1'), API)
    finally:
        await params.close()
asyncio.run(check())
print('Bundled imports and offline initialization OK', platform.machine())
'''


def check_media(bin_dir: Path, data: Path, arch: str):
    prefix = ['/usr/bin/arch', '-' + arch]

    def ffmpeg(*args):
        subprocess.run([*prefix, bin_dir / 'ffmpeg', '-nostdin', '-v', 'error', '-xerror', *args],
                       cwd=data, check=True, timeout=20)

    ffmpeg('-f', 'lavfi', '-i', 'color=size=96x64:rate=5:duration=1', '-c:v', 'mpeg4', 'video.mp4')
    ffmpeg('-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo', '-t', '1', '-c:a', 'aac', 'silence.m4a')
    ffmpeg('-i', 'video.mp4', '-i', 'silence.m4a', '-c', 'copy', '-movflags', '+faststart', 'merged.mp4')
    streams = subprocess.check_output([*prefix, bin_dir / 'ffprobe', '-v', 'error', '-show_entries',
                                       'stream=codec_type', '-of', 'csv=p=0', 'merged.mp4'],
                                      cwd=data, text=True, timeout=20)
    assert sorted(streams.splitlines()) == ['audio', 'video'], streams
    ffmpeg('-i', 'merged.mp4', '-map', '0:v:0', '-map', '0:a:0', '-f', 'null', '-')


def check_service(command, data: Path, env, version):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env['XDOWNLOAD_PORT'] = str(port)
    process = subprocess.Popen([*command, '--managed', '--no-browser'], cwd=data, env=env,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            if not selector.select(40) or process.stdout.readline().strip() != str(port).encode():
                raise RuntimeError('Service did not report its listening port')
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def get(path):
            with opener.open(f'http://127.0.0.1:{port}/{path}', timeout=10) as response:
                return response.read()

        health = json.loads(get('api/health'))
        assert health['version'] == version
        assert all(health[key] for key in ('ok', 'desktop', 'yt_dlp', 'streamlink', 'ffmpeg', 'douk_downloader')), health
        assert not any(health[key] for key in ('douyin_cookie', 'tiktok_cookie', 'ytdlp_cookies_file'))
        # Reproduce opening the app again while the original is serving.
        duplicate = subprocess.run([*command, '--managed', '--no-browser'], cwd=data,
                                   env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=25)
        assert duplicate.returncode == 10 and not duplicate.stdout, duplicate.stderr
        assert json.loads(get('api/health'))['ok'] is True
        assert process.poll() is None
        assert b'id="mode-live"' in get('')
        for name in ('hls.min.js', 'mpegts.js'):
            assert len(get('assets/players/' + name)) > 100000
        assert f'port: {port}' in (data / 'config/app.yaml').read_text(encoding='utf-8')
    finally:
        process.stdin.close()
        try:
            process.wait(timeout=12)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise
        process.stdout.close()
    assert process.returncode == 0, process.returncode


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('app', type=Path)
    parser.add_argument('--arch', choices=['arm64', 'x86_64'], required=True)
    args = parser.parse_args()
    bundle = args.app.resolve()
    resources = bundle / 'Contents/Resources'
    root = resources / 'app'
    python = resources / 'runtime' / args.arch / 'python/bin/python3.12'
    command = [python, '-I', '-B', root / 'scripts/desktop_runner.py']
    assert not (root / 'config').exists()
    with TemporaryDirectory(prefix='x-download test ') as folder:
        data = Path(folder).resolve() / '临时 数据'
        data.mkdir()
        env = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': folder, 'LANG': 'en_US.UTF-8',
               'XDOWNLOAD_USER_DATA': str(data)}
        subprocess.run([python, '-I', '-B', '-c', IMPORTS, root, args.arch], check=True,
                       cwd=data, timeout=60, env=env)
        subprocess.run([*command, '--configure'], input=b'\n' * 6, cwd=data, env=env,
                       stdout=subprocess.DEVNULL, check=True, timeout=15)
        assert (data / 'config/cookies.yaml').is_file()
        check_media(resources / 'bin', data, args.arch)
        version = plistlib.loads((bundle / 'Contents/Info.plist').read_bytes())['CFBundleShortVersionString']
        check_service(command, data, env, version)
    subprocess.run(['codesign', '--verify', '--deep', '--strict', bundle], check=True)
    print(f'{args.arch}: media, config, local service, players, shutdown and signature OK')


if __name__ == '__main__':
    main()
