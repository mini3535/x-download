from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen
import zipfile

from backend import live_ingest as ingest


ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("install_mediamtx", ROOT / "scripts" / "install-mediamtx.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class IngestTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {
            "XDOWNLOAD_MEDIAMTX_BIN": "", "XDOWNLOAD_RTMP_ADDRESS": "0.0.0.0:1935",
            "XDOWNLOAD_HLS_ADDRESS": "127.0.0.1:18888",
        }))
        self.enterContext(patch.object(ingest.shutil, "which", return_value=None))
        self.enterContext(patch.object(ingest, "DATA_ROOT", self.root / "app-data"))
        self.enterContext(patch.object(ingest, "ROOT", self.root / "app-resources" / "app"))
        self.service = ingest.IngestService(self.root, "http://127.0.0.1:8000/api/live/ingest/auth")
        self.addCleanup(self.service.stop)

    def installed(self):
        binary = self.root / "bin" / ("mediamtx.exe" if os.name == "nt" else "mediamtx")
        binary.parent.mkdir(exist_ok=True)
        binary.write_bytes(b"installed binary")
        binary.chmod(0o755)
        return binary

    def fake_process(self, output=b"[RTMP] started with listener on :1935 (TCP/RTMP)\n[HLS] started with listener on :18888 (TCP/HTTP)\n"):
        process = MagicMock()
        process.poll.return_value = None
        process.returncode = None
        process.stdout = io.BytesIO(output)
        return process

    def test_unavailable_does_not_spawn_or_wait(self):
        with patch.object(ingest.subprocess, "Popen") as spawn, patch.object(ingest.time, "monotonic") as clock:
            status = self.service.start()
        spawn.assert_not_called()
        clock.assert_not_called()
        self.assertEqual(set(status), {"available", "running", "error", "rtmp_port", "hls_port"})
        self.assertFalse(status["available"])
        self.assertFalse(status["running"])
        self.assertIn("installation required", status["error"])
        self.assertEqual((status["rtmp_port"], status["hls_port"]), (1935, 18888))

    def test_binary_discovery_and_explicit_override(self):
        binary = self.installed()
        self.assertEqual(self.service._find_binary(), binary.resolve())
        with patch.dict(os.environ, {"XDOWNLOAD_MEDIAMTX_BIN": "missing"}):
            self.assertFalse(self.service.status()["available"])
        other = self.root / "explicit media tool"
        other.write_bytes(b"tool")
        other.chmod(0o755)
        with patch.dict(os.environ, {"XDOWNLOAD_MEDIAMTX_BIN": str(other)}):
            self.assertEqual(self.service._find_binary(), other)
        with patch.object(ingest.shutil, "which", return_value=str(other)):
            self.assertEqual(self.service._find_binary(), other)

    def test_managed_data_binary_is_found_from_nested_room_state(self):
        name = "mediamtx.exe" if os.name == "nt" else "mediamtx"
        binary = ingest.DATA_ROOT / "bin" / name
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b"managed executable")
        binary.chmod(0o755)
        service = ingest.IngestService(self.root / "live-data" / "ingest", self.service.auth_url)
        with patch.object(ingest.shutil, "which", return_value=str(self.installed())):
            self.assertEqual(service._find_binary(), binary.resolve())
        with patch.dict(os.environ, {"XDOWNLOAD_MEDIAMTX_BIN": "missing"}):
            self.assertFalse(service.status()["available"])

    def test_bundled_binary_is_found_beside_application_resources(self):
        name = "mediamtx.exe" if os.name == "nt" else "mediamtx"
        binary = ingest.ROOT.parent / "bin" / name
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b"bundled executable")
        binary.chmod(0o755)
        self.assertEqual(self.service._find_binary(), binary.resolve())
        binary.unlink()
        root_binary = ingest.ROOT / "bin" / name
        root_binary.parent.mkdir(parents=True)
        root_binary.write_bytes(b"application executable")
        root_binary.chmod(0o755)
        self.assertEqual(self.service._find_binary(), root_binary.resolve())

    def test_reader_credentials_are_durable_private_and_concurrent(self):
        credentials = (self.service.reader_user, self.service.reader_password)
        with ThreadPoolExecutor(max_workers=4) as pool:
            services = list(pool.map(lambda _: ingest.IngestService(self.root, self.service.auth_url), range(8)))
        self.assertTrue(all((s.reader_user, s.reader_password) == credentials for s in services))
        # Exercise concurrent first creation, too.
        with ThreadPoolExecutor(max_workers=4) as pool:
            fresh = list(pool.map(lambda _: ingest.IngestService(self.root / "new", self.service.auth_url), range(8)))
        self.assertTrue(all(s.reader_password == fresh[0].reader_password for s in fresh))
        self.assertNotEqual(fresh[0].reader_password, self.service.reader_password)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.service._credentials_path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(self.service._state_dir.stat().st_mode), 0o700)
        public = json.dumps(self.service.status())
        for value in credentials:
            self.assertTrue(value)
            self.assertNotIn(value, public)

    def test_corrupt_credentials_fail_closed_without_replacing_file(self):
        self.installed()
        self.service._credentials_path.write_text('{"password":"sensitive"}')
        broken = ingest.IngestService(self.root, self.service.auth_url)
        with patch.object(ingest.subprocess, "Popen") as spawn:
            status = broken.start()
        spawn.assert_not_called()
        self.assertIn("credentials", status["error"])
        self.assertNotIn("sensitive", json.dumps(status))
        self.assertEqual(broken.reader_password, "")
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            broken.read_source("room")
        self.assertEqual(self.service._credentials_path.read_text(), '{"password":"sensitive"}')

    def test_publish_and_internal_read_contract(self):
        token = "s+e/c&r=e?t #✓"
        details = self.service.publish_details("room_A-1", token, "https://example.test:8443/")
        self.assertEqual(details["rtmp_server"], "rtmp://example.test:1935/live")
        self.assertEqual(details["rtmp_publish_url"], details["rtmp_server"] + "/" + details["stream_key"])
        url = urlsplit(details["rtmp_publish_url"])
        self.assertEqual(url.path, "/live/room_A-1")
        self.assertEqual(parse_qs(url.query), {"user": ["publish-room_A-1"], "pass": [token]})
        self.assertIn("%2B", url.query)
        for host in ("[::1]", "::1", "http://[::1]:8000"):
            self.assertEqual(self.service.publish_details("room", "token", host)["rtmp_server"], "rtmp://[::1]:1935/live")
        source = self.service.read_source("room_A-1")
        self.assertEqual(source["url"], "http://127.0.0.1:18888/live/room_A-1/index.m3u8")
        method, data = source["http_headers"]["Authorization"].split(" ", 1)
        self.assertEqual(method, "Basic")
        self.assertEqual(base64.b64decode(data).decode(), self.service.reader_user + ":" + self.service.reader_password)

    def test_input_cannot_change_room_or_authority(self):
        for room in ("../other", "room/other", "room?user=other", "", ".", "..", None):
            with self.subTest(room=room), self.assertRaises(ValueError):
                self.service.read_source(room)
        for host in ("", "host/path", "user:pass@host", "host?pass=secret", "host\r\nnext", "file:///tmp/tool"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                self.service.publish_details("room", "token", host)

    def test_config_spawn_stop_and_no_inherited_auth_override(self):
        binary = self.installed()
        process = self.fake_process()
        with patch.dict(os.environ, {"MTX_AUTHMETHOD": "internal", "RTSP_AUTHHTTPEXCLUDE": "read"}), \
                patch.object(ingest.subprocess, "Popen", return_value=process) as spawn:
            self.assertTrue(self.service.start()["running"])
            self.assertTrue(self.service.start()["running"])
        spawn.assert_called_once()
        self.assertEqual(spawn.call_args.args[0], [str(binary), str(self.service._config_path)])
        self.assertFalse(spawn.call_args.kwargs["shell"])
        self.assertFalse(any(k.startswith(("MTX_", "RTSP_")) for k in spawn.call_args.kwargs["env"]))
        config = json.loads(self.service._config_path.read_text())
        self.assertEqual(config["authMethod"], "http")
        self.assertEqual(config["authHTTPAddress"], self.service.auth_url)
        self.assertEqual(config["authHTTPExclude"], [])
        self.assertEqual(config["authInternalUsers"], [])
        self.assertEqual(config["rtmpAddress"], "0.0.0.0:1935")
        self.assertEqual(config["hlsAddress"], "127.0.0.1:18888")
        for disabled in ("api", "metrics", "pprof", "playback", "webrtc", "srt", "rtsp", "ui", "moq"):
            self.assertFalse(config[disabled])
        self.assertEqual(config["pathDefaults"]["source"], "publisher")
        self.assertEqual(config["paths"]["all_others"]["source"], "publisher")
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.service._config_path.stat().st_mode), 0o600)
        self.service.stop()
        self.service.stop()
        process.terminate.assert_called_once()
        process.wait.assert_called_once()
        self.assertFalse(self.service.status()["running"])

    def test_stop_kills_an_unresponsive_child(self):
        self.installed()
        process = self.fake_process()
        process.wait.side_effect = [subprocess.TimeoutExpired("mediamtx", 3), 0]
        with patch.object(ingest.subprocess, "Popen", return_value=process):
            self.service.start()
            self.service.stop()
        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual(process.wait.call_count, 2)

    def test_spawn_failure_and_daemon_failure_do_not_expose_credentials(self):
        self.installed()
        private = self.service.reader_user + ":" + self.service.reader_password
        with patch.object(ingest.subprocess, "Popen", side_effect=OSError(private)):
            self.assertNotIn(self.service.reader_password, self.service.start()["error"])
        process = self.fake_process((private + "\n").encode() * 150)
        process.poll.return_value = 1
        process.returncode = 1
        with patch.object(ingest.subprocess, "Popen", return_value=process):
            status = self.service.start()
        self.assertIn("exited with code 1", status["error"])
        self.assertNotIn(self.service.reader_password, json.dumps(status))
        self.assertLessEqual(sum(map(len, self.service._stderr)), ingest._LOG_CHUNKS * ingest._LOG_CHUNK_SIZE)
        self.assertNotIn(self.service.reader_password, "".join(self.service._stderr))

    def test_unready_child_is_stopped_with_a_bounded_timeout(self):
        self.installed()
        process = self.fake_process(b"")
        with patch.object(ingest.subprocess, "Popen", return_value=process), patch.object(ingest, "_START_TIMEOUT", 0):
            status = self.service.start()
        self.assertFalse(status["running"])
        self.assertIn("startup timeout", status["error"])
        process.terminate.assert_called_once()

    def test_configurable_rtmp_port_and_invalid_configuration(self):
        self.installed()
        with patch.dict(os.environ, {"XDOWNLOAD_RTMP_ADDRESS": "[::]:21935"}):
            service = ingest.IngestService(self.root, self.service.auth_url)
        self.assertEqual(service.status()["rtmp_port"], 21935)
        self.assertEqual(service.publish_details("room", "token", "example.test")["rtmp_server"], "rtmp://example.test:21935/live")
        for address in ("host:0", "host:65536", "host:not-a-port", "host:1935/path"):
            with patch.dict(os.environ, {"XDOWNLOAD_RTMP_ADDRESS": address}):
                invalid = ingest.IngestService(self.root, self.service.auth_url)
            with patch.object(ingest.subprocess, "Popen") as spawn:
                self.assertIn("Invalid", invalid.start()["error"])
            spawn.assert_not_called()

    def test_hls_address_env_remains_loopback_and_matches_reader(self):
        with patch.dict(os.environ, {"XDOWNLOAD_HLS_ADDRESS": "127.0.0.1:28888"}):
            service = ingest.IngestService(self.root, self.service.auth_url)
        self.assertEqual(service.status()["hls_port"], 28888)
        self.assertEqual(service._configuration()["hlsAddress"], "127.0.0.1:28888")
        self.assertEqual(service.read_source("room")["url"], "http://127.0.0.1:28888/live/room/index.m3u8")
        self.installed()
        with patch.dict(os.environ, {"XDOWNLOAD_HLS_ADDRESS": "0.0.0.0:18888"}):
            invalid = ingest.IngestService(self.root, self.service.auth_url)
        with patch.object(ingest.subprocess, "Popen") as spawn:
            self.assertIn("Invalid", invalid.start()["error"])
        spawn.assert_not_called()

    def test_example_config_and_runtime_config_agree(self):
        import yaml
        example = yaml.safe_load((ROOT / "deploy" / "mediamtx.example.yml").read_text())
        self.assertEqual(example, self.service._configuration())


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(installer, "DATA_ROOT", self.root / "app-data"))
        self.enterContext(patch.object(installer, "ROOT", self.root / "checkout"))

    def archive(self, windows=False, link=False):
        content = io.BytesIO()
        binary = b"official test executable"
        if windows:
            with zipfile.ZipFile(content, "w") as target:
                target.writestr("mediamtx.exe", binary)
                target.writestr("../../outside", b"must not extract")
        else:
            with tarfile.open(fileobj=content, mode="w:gz") as target:
                info = tarfile.TarInfo("mediamtx")
                if link:
                    info.type = tarfile.SYMTYPE
                    info.linkname = "../../outside"
                    target.addfile(info)
                else:
                    info.size = len(binary)
                    target.addfile(info, io.BytesIO(binary))
                info = tarfile.TarInfo("../../outside")
                info.size = 1
                target.addfile(info, io.BytesIO(b"x"))
        return content.getvalue(), binary

    def release(self, system="darwin", machine="arm64", archive=None):
        name = f"mediamtx_v1.23.0_{system}_{machine}." + ("zip" if system == "windows" else "tar.gz")
        archive = archive or self.archive(windows=system == "windows")[0]
        checksum = hashlib.sha256(archive).hexdigest()
        manifest = f"{checksum}  {name}\n".encode()
        blobs = {name: archive, "checksums.sha256": manifest}
        release = {"tag_name": "v1.23.0", "prerelease": False, "draft": False, "assets": [
            {"name": n, "browser_download_url": f"{installer.RELEASES}/v1.23.0/{n}",
             "digest": "sha256:" + hashlib.sha256(b).hexdigest()} for n, b in blobs.items()
        ]}
        return release, blobs

    def downloads(self, blobs):
        def download(url, target, limit):
            target.write_bytes(blobs[url.rsplit("/", 1)[1]])
        return download

    def test_official_platform_architectures(self):
        for system, machine, target in (
            ("Darwin", "arm64", ("darwin", "arm64")), ("Darwin", "x86_64", ("darwin", "amd64")),
            ("Linux", "aarch64", ("linux", "arm64")), ("Linux", "x86_64", ("linux", "amd64")),
            ("Linux", "armv7l", ("linux", "armv7")), ("Linux", "armv6l", ("linux", "armv6")),
            ("Windows", "AMD64", ("windows", "amd64")),
        ):
            with self.subTest(system=system, machine=machine):
                self.assertEqual(installer.platform_target(system, machine), target)
        with self.assertRaises(ValueError):
            installer.platform_target("Linux", "i686")

    def test_default_cli_install_is_discovered_without_a_binary_override(self):
        system, machine = installer.platform_target()
        release, blobs = self.release(system, machine)
        data_root = self.root / "checkout"
        output = io.StringIO()
        with (
            patch.object(installer, "DATA_ROOT", data_root),
            patch.object(installer, "_release", return_value=release),
            patch.object(installer, "_download", side_effect=self.downloads(blobs)),
            patch.object(installer.sys, "argv", ["install-mediamtx.py"]),
            patch.object(installer.sys, "stdout", output),
        ):
            self.assertEqual(installer.main(), 0)
        result = json.loads(output.getvalue())
        binary = data_root / "bin" / ("mediamtx.exe" if system == "windows" else "mediamtx")
        self.assertEqual(Path(result["binary"]), binary)
        self.assertEqual((binary.parent / ".gitignore").read_text(), "*\n")
        with (
            patch.object(ingest, "DATA_ROOT", data_root),
            patch.object(ingest, "ROOT", installer.ROOT),
            patch.object(ingest.shutil, "which", return_value=None),
            patch.dict(os.environ, {"XDOWNLOAD_MEDIAMTX_BIN": ""}),
        ):
            service = ingest.IngestService(data_root / "live-data" / "ingest", "http://127.0.0.1:18113/api/live/ingest/auth")
            self.assertEqual(service._find_binary(), binary)
            self.assertTrue(service.status()["available"])

    def test_default_install_in_checkout_does_not_create_untracked_git_files(self):
        git = shutil.which("git")
        if not git:
            self.skipTest("git is needed to verify runtime ignore behavior")
        repo = self.root / "repo"
        subprocess.run([git, "init", "-q", str(repo)], check=True, capture_output=True)
        with patch.object(installer, "ROOT", repo), patch.object(installer, "DATA_ROOT", repo):
            binary_dir = installer._prepare_destination(None)
            # Preserve existing rules while making exclusions effective at the end.
            (binary_dir / ".gitignore").write_text("*\n!mediamtx\n# existing rule\n")
            installer._prepare_destination(None)
        (binary_dir / "mediamtx").write_bytes(b"runtime executable")
        (binary_dir / "mediamtx.exe").write_bytes(b"runtime executable")
        staging = binary_dir / ".mediamtx-install-test"
        staging.mkdir()
        (staging / "dependency.tar.gz").write_bytes(b"in progress")
        status = subprocess.run([git, "status", "--porcelain", "--untracked-files=all"],
                                cwd=repo, check=True, capture_output=True, text=True)
        self.assertEqual(status.stdout, "")
        self.assertIn("# existing rule", (binary_dir / ".gitignore").read_text())

    def test_bundled_install_uses_writable_data_instead_of_readonly_app(self):
        system, machine = installer.platform_target()
        release, blobs = self.release(system, machine)
        app = self.root / "Resources" / "app"
        app.mkdir(parents=True)
        if os.name != "nt":
            app.chmod(0o555)
            self.addCleanup(app.chmod, 0o755)
        with patch.object(installer, "ROOT", app), patch.object(installer, "_release", return_value=release), \
                patch.object(installer, "_download", side_effect=self.downloads(blobs)):
            result = installer.install(system=system, machine=machine)
        self.assertEqual(Path(result["binary"]).parent, installer.DATA_ROOT / "bin")
        self.assertFalse((app / "bin").exists())
        self.assertFalse((app.parent / "bin").exists())

    def test_separate_process_uses_same_bundled_data_root_for_installer_and_service(self):
        data_root = self.root / "User Data"
        env = {**os.environ, "XDOWNLOAD_BUNDLED": "1", "XDOWNLOAD_USER_DATA": str(data_root)}
        code = (
            "import json, runpy, sys; "
            "script = runpy.run_path(sys.argv[1]); "
            "from backend.live_ingest import DATA_ROOT; "
            "print(json.dumps([str(script['DATA_ROOT']), str(DATA_ROOT)]))"
        )
        result = subprocess.run([sys.executable, "-c", code, str(ROOT / "scripts" / "install-mediamtx.py")],
                                cwd=self.root, env=env, check=True, capture_output=True, text=True)
        self.assertEqual(json.loads(result.stdout), [str(data_root), str(data_root)])

    def test_verified_tar_and_zip_install_only_the_binary(self):
        for system, machine in (("darwin", "arm64"), ("windows", "amd64"), ("linux", "armv7")):
            release, blobs = self.release(system, machine)
            with self.subTest(system=system), patch.object(installer, "_release", return_value=release), \
                    patch.object(installer, "_download", side_effect=self.downloads(blobs)):
                target = self.root / system
                result = installer.install(target, system=system, machine=machine)
            self.assertEqual(result["version"], "v1.23.0")
            self.assertEqual(Path(result["binary"]).read_bytes(), b"official test executable")
            self.assertEqual(len(list(target.iterdir())), 1)
            self.assertFalse((self.root / "outside").exists())

    def test_corrupt_archive_preserves_the_previously_installed_binary(self):
        release, blobs = self.release()
        name = next(n for n in blobs if n != "checksums.sha256")
        blobs[name] = b"corrupt or substituted archive"
        installed = self.root / "mediamtx"
        installed.write_bytes(b"previous verified binary")
        with patch.object(installer, "_release", return_value=release), \
                patch.object(installer, "_download", side_effect=self.downloads(blobs)), \
                patch.object(installer, "_extract_binary") as extract:
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                installer.install(self.root, system="darwin", machine="arm64")
        extract.assert_not_called()
        self.assertEqual(installed.read_bytes(), b"previous verified binary")
        self.assertEqual(list(self.root.iterdir()), [installed])

    def test_checksum_is_for_the_exact_asset_and_unambiguous(self):
        good = "a" * 64 + "  selected.tar.gz\n"
        self.assertEqual(installer._checksum(good, "selected.tar.gz"), "a" * 64)
        for manifest in (good, good + good, "wrong  selected.tar.gz"):
            selected = "different.tar.gz" if manifest == good else "selected.tar.gz"
            with self.assertRaises(ValueError):
                installer._checksum(manifest, selected)

    def test_manifest_digest_and_unofficial_asset_are_rejected(self):
        release, blobs = self.release()
        blobs["checksums.sha256"] += b"modified"
        with patch.object(installer, "_release", return_value=release), \
                patch.object(installer, "_download", side_effect=self.downloads(blobs)):
            with self.assertRaisesRegex(ValueError, "manifest digest mismatch"):
                installer.install(self.root, system="darwin", machine="arm64")
        release["assets"][0]["browser_download_url"] = "https://example.test/substitute.tar.gz"
        with patch.object(installer, "_release", return_value=release), patch.object(installer, "_download") as download:
            with self.assertRaisesRegex(ValueError, "outside the official"):
                installer.install(self.root, system="darwin", machine="arm64")
        download.assert_not_called()

    def test_symlink_binary_and_missing_official_architecture_are_rejected(self):
        release, blobs = self.release(archive=self.archive(link=True)[0])
        with patch.object(installer, "_release", return_value=release), \
                patch.object(installer, "_download", side_effect=self.downloads(blobs)):
            with self.assertRaisesRegex(ValueError, "regular executable"):
                installer.install(self.root, system="darwin", machine="arm64")
            with self.assertRaisesRegex(ValueError, "does not provide"):
                installer.install(self.root, system="windows", machine="arm64")

    def test_only_official_stable_release_metadata_is_accepted(self):
        for changes in ({"prerelease": True}, {"draft": True}, {"tag_name": "v1.24.0-rc1"}, {"tag_name": "v1.22.0"}):
            release = {"tag_name": "v1.23.0", **changes}
            response = MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps(release).encode()
            with patch.object(installer.urllib.request, "urlopen", return_value=response), self.assertRaises(ValueError):
                installer._release("v1.23.0")


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@unittest.skipUnless(os.environ.get("XDOWNLOAD_TEST_MEDIAMTX_BIN"), "set XDOWNLOAD_TEST_MEDIAMTX_BIN for real relay/auth validation")
class RealMediaMTXTests(unittest.TestCase):
    def test_rtmp_publish_and_hls_read_both_require_the_backend_callback(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            try:
                import imageio_ffmpeg
                ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
            except ImportError:
                self.skipTest("ffmpeg is needed for real RTMP publishing")
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        requests = []
        service = None

        class Auth(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(body)
                common = body.get("path") == "live/local-room"
                publish = (body.get("action") == "publish" and body.get("protocol") == "rtmp"
                           and body.get("user") == "publish-local-room" and body.get("password") == "test-token")
                read = (body.get("action") == "read" and body.get("protocol") == "hls"
                        and body.get("user") == service.reader_user and body.get("password") == service.reader_password)
                self.send_response(204 if common and (publish or read) else 403)
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Auth)
        server.daemon_threads = True
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)
        self.enterContext(patch.dict(os.environ, {
            "XDOWNLOAD_MEDIAMTX_BIN": os.environ["XDOWNLOAD_TEST_MEDIAMTX_BIN"],
            "XDOWNLOAD_RTMP_ADDRESS": f"127.0.0.1:{free_port()}",
            "XDOWNLOAD_HLS_ADDRESS": f"127.0.0.1:{free_port()}",
        }))
        # Both ports are isolated, so a concurrently running application is unaffected.
        service = ingest.IngestService(root, f"http://127.0.0.1:{server.server_port}/api/live/ingest/auth")
        self.addCleanup(service.stop)
        self.assertTrue(service.start()["running"], service.status())
        self.assertEqual(service.status()["error"], "")
        output = self.enterContext(tempfile.TemporaryFile())
        base = [ffmpeg, "-hide_banner", "-loglevel", "error", "-re", "-f", "lavfi", "-i",
                "color=c=blue:s=160x90:r=10", "-an", "-c:v", "libx264", "-threads", "1",
                "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p", "-g", "10",
                "-t", "25", "-f", "flv"]
        denied = service.publish_details("local-room", "wrong-token", "127.0.0.1")["rtmp_publish_url"]
        rejected = subprocess.run(base + [denied], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=output, timeout=10)
        self.assertNotEqual(rejected.returncode, 0)
        url = service.publish_details("local-room", "test-token", "127.0.0.1")["rtmp_publish_url"]
        publisher = subprocess.Popen(base + [url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=output)

        def stop_publisher():
            if publisher.poll() is None:
                publisher.terminate()
                try:
                    publisher.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    publisher.kill()
                    publisher.wait(timeout=3)

        self.addCleanup(stop_publisher)
        source = service.read_source("local-room")
        deadline = time.monotonic() + 12
        while True:
            try:
                with urlopen(Request(source["url"], headers=source["http_headers"]), timeout=3) as response:
                    playlist = response.read()
                self.assertIn(b"#EXTM3U", playlist)
                break
            except (HTTPError, TimeoutError):
                if time.monotonic() >= deadline or publisher.poll() is not None:
                    self.fail("The local authenticated RTMP publisher did not produce an HLS playlist")
                time.sleep(0.1)
        for headers in ({}, {"Authorization": "Basic " + base64.b64encode(b"wrong:wrong").decode()}):
            with self.assertRaises(HTTPError) as denied_read:
                urlopen(Request(source["url"], headers=headers), timeout=3)
            self.assertIn(denied_read.exception.code, (401, 403))
        self.assertTrue(any(r.get("action") == "publish" and r.get("password") == "wrong-token" for r in requests))
        self.assertTrue(any(r.get("action") == "publish" and r.get("password") == "test-token" for r in requests))
        self.assertTrue(any(r.get("action") == "read" and r.get("user") == service.reader_user for r in requests))
        self.assertTrue(any(r.get("action") == "read" and not r.get("user") for r in requests))
        self.assertTrue(any(r.get("action") == "read" and r.get("user") == "wrong" for r in requests))
        self.assertNotIn(service.reader_password, json.dumps(service.status()))
        stop_publisher()
        service.stop()
        self.assertFalse(service.status()["running"])


if __name__ == "__main__":
    unittest.main()
