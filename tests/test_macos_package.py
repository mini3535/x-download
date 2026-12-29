"""Offline checks for desktop packaging. These also run on Linux."""
import hashlib
import http.client
import json
import os
import re
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from deploy.macos import build_app as builder
from scripts import desktop_runner as desktop


class MacPackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.data = self.tmp / '用户 数据'
        self.env = {**os.environ, 'HOME': str(self.tmp), 'XDOWNLOAD_USER_DATA': str(self.data),
                    'XDOWNLOAD_BUNDLED': '0', 'XDOWNLOAD_INVITE_MODE': '0'}
        self.command = [sys.executable, '-I', '-B', builder.REPO / 'scripts/desktop_runner.py']

    def test_universal_helpers_include_both_architectures(self):
        self.assertEqual(set(builder.PYTHON_BUILDS), {'arm64', 'x86_64'})
        slices = [self.tmp / arch for arch in builder.PYTHON_BUILDS]
        output = self.tmp / 'bin' / 'ffprobe'
        output.parent.mkdir()
        output.touch()
        with patch.object(builder, 'run') as run:
            builder.universal_binary(slices, output)
        run.assert_any_call('lipo', '-create', *slices, '-output', output)
        for arch in ('arm64', 'x86_64'):
            run.assert_any_call('lipo', '-verify_arch', arch, output)
        self.assertTrue(os.access(output, os.X_OK))

    def test_bundle_file_allowlist(self):
        self.assertEqual(len(builder.APP_FILES), len(set(builder.APP_FILES)))
        for name in builder.APP_FILES:
            self.assertTrue(name.startswith(('backend/', 'scripts/', 'web/')))
            self.assertNotIn('..', Path(name).parts)
            self.assertTrue((builder.REPO / name).is_file(), name)
        source = self.tmp / 'source'
        destination = self.tmp / 'app'
        for name in [*builder.APP_FILES, 'config/app.yaml', 'config/cookies.yaml', 'backend/.env',
                     'scripts/private.py', 'web/export.json', 'vendor/TikTokDownloader/Volume/local.db']:
            target = source / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch()
        builder.copy_sources(source, destination)
        copied = {p.relative_to(destination).as_posix() for p in destination.rglob('*') if p.is_file()}
        self.assertEqual(copied, set(builder.APP_FILES))

    def test_workbench_resources_in_both_desktop_and_linux_packages(self):
        from deploy.linux.setup_server import ASSETS
        web = builder.REPO / 'web'
        html = (web / 'index.html').read_text(encoding='utf-8')
        files = set(re.findall(r'"[.]/assets/([a-z0-9.-]+)"', html))
        self.assertTrue({'theme.css', 'workbench.css', 'workbench.js', 'platforms.js'} <= files)
        for css in tuple(name for name in files if name.endswith('.css')):
            styles = (web / 'assets' / css).read_text(encoding='utf-8')
            files.update(re.findall(r"url[(]'([a-z0-9.-]+)'[)]", styles))
        self.assertTrue({'coast.svg', 'conductor.svg', 'harbor.svg', 'x-download-mark.svg'} <= files)
        for name in files:
            self.assertIn('web/assets/' + name, builder.APP_FILES)
            self.assertIn('web/assets/' + name, ASSETS)

    def test_offline_cache_rejects_wrong_content_without_downloading(self):
        path = self.tmp / 'cache'
        path.write_bytes(b'archive')
        digest = hashlib.sha256(b'archive').hexdigest()
        with patch.object(builder, 'run') as run:
            self.assertEqual(builder.download('unused', path, digest, True), path)
            path.write_bytes(b'incomplete')
            with self.assertRaises(SystemExit):
                builder.download('unused', path, digest, True)
            run.assert_not_called()

    def test_dependencies_locked_with_integrity_hashes(self):
        seen = set()
        for line in (builder.HERE / 'requirements-app.txt').read_text().splitlines():
            if not line or line.startswith('#'):
                continue
            self.assertRegex(line, r'^[a-z0-9-]+==[a-z0-9.]+( --hash=sha256:[0-9a-f]{64})+$')
            key = line.split('==')[0]
            self.assertNotIn(key, seen)
            seen.add(key)
        self.assertTrue({'yt-dlp', 'streamlink', 'uvicorn', 'fastapi', 'curl-cffi'} <= seen)

    def test_players_are_local_and_match_license_manifest(self):
        web = builder.REPO / 'web'
        html = (web / 'index.html').read_text(encoding='utf-8')
        players = web / 'assets/players'
        notice = (players / 'NOTICE.txt').read_text(encoding='utf-8')
        self.assertIn('"/assets/players/" + path', html)
        self.assertNotIn('cdn.jsdelivr.net', html)
        for name in ('hls.min.js', 'mpegts.js'):
            self.assertIn(f'"{name}"', html)
            self.assertIn(f'web/assets/players/{name}', builder.APP_FILES)
            self.assertIn(builder.sha256(players / name), notice)

    def test_application_support_is_exclusive_to_bundle(self):
        code = '''
import sys, os
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from scripts import bootstrap
from backend import paths
base = Path(sys.argv[2]).resolve()
assert paths.DATA_ROOT == base
assert paths.CONFIG_DIR == bootstrap.CONFIG_DIR == base / 'config'
assert paths.APP_CONFIG == bootstrap.APP_CONFIG == base / 'config/app.yaml'
assert paths.DOWNLOAD_DIR == base / 'download'
assert paths.WEB == paths.ROOT / 'web'
'''
        for mode, directory in [('0', builder.REPO), ('1', self.data),
                                ('1', self.tmp / 'Library/Application Support/x-download')]:
            env = {**self.env, 'XDOWNLOAD_BUNDLED': mode}
            if directory.name == 'x-download':
                env.pop('XDOWNLOAD_USER_DATA')
            subprocess.run([sys.executable, '-I', '-S', '-B', '-c', code, builder.REPO, directory],
                           env=env, cwd=self.tmp, check=True, timeout=15)

    def test_setup_wizard_writes_to_private_directory(self):
        subprocess.run([*self.command, '--configure'], input=b'\n' * 6, env=self.env,
                       cwd=self.tmp, stdout=subprocess.DEVNULL, check=True, timeout=15)
        config = self.data / 'config/cookies.yaml'
        self.assertIn('douyin_cookie: ""', config.read_text(encoding='utf-8'))
        self.assertEqual(config.stat().st_mode & 0o077, 0)

    def test_health_probe_requires_x_download_fields_and_never_follows_redirects(self):
        health = {'ok': True, 'desktop': True, 'yt_dlp': True, 'streamlink': False,
                  'ffmpeg': True, 'douk_downloader': True}
        for status, body, expected in [
            (200, health, True), (200, {**health, 'desktop': False}, False),
            (200, {k:v for k,v in health.items() if k != 'desktop'}, False),
            (200, {'ok': True}, False), (200, [], False),
            (200, {**health, 'ffmpeg': 'true'}, False), (200, {**health, 'ok': False}, False),
            (302, health, False), (503, health, False),
        ]:
            with self.subTest(status=status, body=body), patch.object(http.client, 'HTTPConnection') as connection:
                response = connection.return_value.getresponse.return_value.__enter__.return_value
                response.status = status
                response.read.return_value = json.dumps(body).encode()
                self.assertEqual(desktop.is_desktop_service(18111), expected)
                connection.assert_called_once_with('127.0.0.1', 18111, timeout=0.75)
                connection.return_value.request.assert_called_once_with('GET', '/api/health')
                connection.return_value.close.assert_called_once()

    def test_duplicate_waits_for_first_copy_without_opening_a_browser(self):
        with (patch.object(desktop, 'is_desktop_service', side_effect=[False, True]),
              patch.object(desktop.time, 'sleep'), patch('webbrowser.open') as browser):
            self.assertTrue(desktop.existing_service(18555))
            browser.assert_not_called()

    def test_duplicate_respects_disabled_browser_and_foreign_port(self):
        with (patch.object(desktop, 'is_desktop_service', side_effect=[True, False, False, False]),
              patch.object(desktop.time, 'sleep'), patch('webbrowser.open') as browser):
            self.assertTrue(desktop.existing_service(18111))
            self.assertFalse(desktop.existing_service(18111))
            browser.assert_not_called()

    def test_occupied_port_will_not_be_claimed_or_stopped(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            result = subprocess.run([*self.command, '--no-browser'], capture_output=True, cwd=self.tmp,
                                    env={**self.env, 'XDOWNLOAD_PORT': str(port)}, timeout=20)
            self.assertEqual(result.returncode, desktop.PORT_BUSY, result.stderr)
            self.assertEqual(result.stdout, b'')
            self.assertIn(str(port).encode(), result.stderr)
            with socket.create_connection(('127.0.0.1', port), timeout=2):
                pass
