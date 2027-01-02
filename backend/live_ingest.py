"""Manage a local MediaMTX publisher/HLS relay; authorization belongs to the API.

Configuration is based on the official v1.23.0 release, not the upstream main
branch. The callback must authorize every request: publish-<room_id> may publish
only to live/<room_id>, and reader_user/reader_password may read those paths.
"""
from __future__ import annotations

import base64
from collections import deque
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from urllib.parse import quote, urlencode, urlsplit

from backend.paths import DATA_ROOT, ROOT


HLS_ADDRESS = "127.0.0.1:18888"
INSTALL_REQUIRED = (
    "MediaMTX installation required: run python3 scripts/install-mediamtx.py "
    "or set XDOWNLOAD_MEDIAMTX_BIN to the installed executable."
)
_ROOM_ID = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}\Z")
_LOG_CHUNKS = 32
_LOG_CHUNK_SIZE = 1024
_START_TIMEOUT = 5.0
_STOP_TIMEOUT = 3.0


def _listen_port(address: str) -> int:
    parsed = urlsplit("//" + address)
    if (
        parsed.username is not None or parsed.password is not None
        or parsed.path or parsed.query or parsed.fragment
        or parsed.port is None or not 1 <= parsed.port <= 65535
        or any(c.isspace() for c in address)
    ):
        raise ValueError("Invalid listen address")
    return parsed.port


def _room_id(value: str) -> str:
    if not isinstance(value, str) or not _ROOM_ID.fullmatch(value):
        raise ValueError("Invalid ingest room ID")
    return value


class IngestService:
    def __init__(self, root: Path, auth_url: str):
        self.root = Path(root).expanduser().resolve()
        self.auth_url = auth_url
        self.reader_user = ""
        self.reader_password = ""
        self.rtmp_address = os.environ.get("XDOWNLOAD_RTMP_ADDRESS", "0.0.0.0:1935")
        self.hls_address = os.environ.get("XDOWNLOAD_HLS_ADDRESS", HLS_ADDRESS)
        self.rtmp_port = 1935
        self.hls_port = 18888
        self._state_dir = self.root / "config" / "live-ingest"
        self._config_path = self._state_dir / "mediamtx.yml"
        self._credentials_path = self._state_dir / "reader.json"
        self._lock = threading.RLock()
        self._log_lock = threading.Lock()
        self._stderr: deque[str] = deque(maxlen=_LOG_CHUNKS)
        self._process: subprocess.Popen | None = None
        self._output_thread: threading.Thread | None = None
        self._error = ""
        self._setup_error = ""
        try:
            self.rtmp_port = _listen_port(self.rtmp_address)
            self.hls_port = _listen_port(self.hls_address)
            if urlsplit("//" + self.hls_address).hostname != "127.0.0.1":
                raise ValueError("HLS must bind to IPv4 loopback")
            callback = urlsplit(auth_url)
            if (
                callback.scheme not in {"http", "https"} or not callback.hostname
                or callback.username is not None or callback.password is not None
                or callback.fragment or any(c.isspace() for c in auth_url)
            ):
                raise ValueError("Invalid callback URL")
            # Check invalid numeric callback ports without making a network request.
            callback.port
        except (TypeError, ValueError):
            self._setup_error = "Invalid MediaMTX listen address or authentication callback URL."
        try:
            self._load_reader_credentials()
        except (OSError, ValueError, TypeError, KeyError):
            # Neither exception strings nor daemon output are public: both can
            # contain credentials reflected by an authentication server.
            self._setup_error = "Unable to load private MediaMTX reader credentials."

    def _load_reader_credentials(self) -> None:
        self._state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._state_dir.chmod(0o700)
        if not self._credentials_path.exists():
            credentials = {
                "user": "ingest-reader-" + secrets.token_hex(12),
                "password": secrets.token_urlsafe(48),
            }
            # Link a fully written private file into place without overwriting a
            # concurrent instance's credentials or exposing a partial JSON file.
            fd, name = tempfile.mkstemp(dir=self._state_dir, prefix=".reader-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as target:
                    json.dump(credentials, target)
                    target.flush()
                    os.fsync(target.fileno())
                try:
                    os.link(name, self._credentials_path)
                except FileExistsError:
                    pass
            finally:
                os.unlink(name)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(self._credentials_path, flags)
        with os.fdopen(fd, "r", encoding="utf-8") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError("Invalid credentials file")
            if hasattr(os, "fchmod"):
                os.fchmod(source.fileno(), 0o600)
            data = json.loads(source.read(4097))
        user, password = data["user"], data["password"]
        if (
            not isinstance(user, str) or not re.fullmatch(r"ingest-reader-[a-f0-9]{24}", user)
            or not isinstance(password, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", password)
        ):
            raise ValueError("Invalid credentials")
        self.reader_user, self.reader_password = user, password

    def _find_binary(self) -> Path | None:
        configured = os.environ.get("XDOWNLOAD_MEDIAMTX_BIN", "").strip()
        if configured:
            # An explicit but broken override must not silently select another binary.
            candidate = Path(configured).expanduser()
            if not candidate.is_absolute():
                candidate = self.root / candidate
            candidates = [candidate]
        else:
            name = "mediamtx.exe" if os.name == "nt" else "mediamtx"
            found = shutil.which("mediamtx")
            # The room manager passes a state subdirectory as root, not the app
            # installation directory. Match the installer's writable DATA_ROOT.
            candidates = [DATA_ROOT / "bin" / name, ROOT.parent / "bin" / name, ROOT / "bin" / name]
            if found:
                candidates.append(Path(found))
            candidates.append(self.root / "bin" / name)
        for candidate in candidates:
            if candidate.is_file() and (os.name == "nt" or os.access(candidate, os.X_OK)):
                return candidate.resolve()
        return None

    def _configuration(self) -> dict:
        return {
            "logLevel": "info",
            "logDestinations": ["stdout"],
            "authMethod": "http",
            "authHTTPAddress": self.auth_url,
            "authHTTPExclude": [],
            "authInternalUsers": [],
            "ui": False,
            "api": False,
            "metrics": False,
            "pprof": False,
            "playback": False,
            "rtsp": False,
            "webrtc": False,
            "srt": False,
            "moq": False,
            "rtmp": True,
            "rtmpAddress": self.rtmp_address,
            "rtmpEncryption": "no",
            "rtmpTrustedProxies": [],
            "hls": True,
            "hlsAddress": self.hls_address,
            "hlsEncryption": False,
            "hlsAllowOrigins": [],
            "hlsTrustedProxies": [],
            "hlsCDNSecret": "",
            "hlsVariant": "mpegts",
            "hlsAlwaysRemux": False,
            "pathDefaults": {"source": "publisher", "record": False, "overridePublisher": False},
            "paths": {"all_others": {"source": "publisher"}},
        }

    def _write_config(self) -> None:
        fd, name = tempfile.mkstemp(dir=self._state_dir, prefix=".mediamtx-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as target:
                # JSON is also YAML; this avoids a YAML dependency in this adapter.
                json.dump(self._configuration(), target, indent=2)
                target.write("\n")
            os.replace(name, self._config_path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def _collect_output(self, process: subprocess.Popen, ready: threading.Event) -> None:
        opened = set()
        authorization = base64.b64encode(f"{self.reader_user}:{self.reader_password}".encode()).decode()
        private_values = (self.reader_user, self.reader_password, authorization)
        try:
            with process.stdout as source:
                while chunk := source.readline(_LOG_CHUNK_SIZE):
                    line = chunk.decode("utf-8", errors="replace")
                    for name in ("RTMP", "HLS"):
                        if f"[{name}]" in line and ("started with listener" in line or "listener opened" in line):
                            opened.add(name)
                    if len(opened) == 2:
                        ready.set()
                    for value in private_values:
                        if value:
                            line = line.replace(value, "[private]")
                    with self._log_lock:
                        self._stderr.append(line)
        except (OSError, ValueError):
            pass

    def start(self) -> dict:
        """Start only an installed binary; never acquire dependencies implicitly."""
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return self.status()
            if self._process is not None:
                self._stop_process()
            binary = self._find_binary()
            if binary is None:
                self._error = INSTALL_REQUIRED
                return self.status()
            if self._setup_error:
                return self.status()
            self._error = ""
            with self._log_lock:
                self._stderr.clear()
            try:
                self._write_config()
                # MediaMTX accepts configuration overrides from its environment.
                # Do not let inherited values re-enable protocols or bypass auth.
                env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("MTX_", "RTSP_"))}
                self._process = subprocess.Popen(
                    [str(binary), str(self._config_path)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    cwd=self._state_dir, env=env, shell=False,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
            except (OSError, ValueError, subprocess.SubprocessError):
                self._error = "Unable to start MediaMTX; check the installed executable and private config directory."
                return self.status()
            ready = threading.Event()
            self._output_thread = threading.Thread(
                target=self._collect_output, args=(self._process, ready),
                name="live-ingest-output", daemon=True,
            )
            self._output_thread.start()
            deadline = time.monotonic() + _START_TIMEOUT
            while self._process.poll() is None and time.monotonic() < deadline:
                if ready.wait(0.02):
                    return self.status()
            if self._process.poll() is None:
                self._error = "MediaMTX did not open both ingest listeners before the startup timeout."
            else:
                self._error = f"MediaMTX exited with code {self._process.returncode}; check listen addresses and binary version."
            self._stop_process()
            return self.status()

    def _stop_process(self) -> None:
        process = self._process
        if process is None:
            return
        try:
            if process.poll() is None:
                try:
                    process.terminate()
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=_STOP_TIMEOUT)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    process.wait(timeout=_STOP_TIMEOUT)
            else:
                process.wait(timeout=_STOP_TIMEOUT)
        finally:
            if self._output_thread is not None:
                self._output_thread.join(timeout=1)
                self._output_thread = None
            if process.stdout is not None:
                process.stdout.close()
            self._process = None

    def stop(self) -> None:
        with self._lock:
            self._stop_process()
            self._error = ""

    def status(self) -> dict:
        with self._lock:
            running = self._process is not None and self._process.poll() is None
            if self._process is not None and not running and not self._error:
                self._error = f"MediaMTX exited with code {self._process.returncode}; check listen addresses and binary version."
            available = self._find_binary() is not None
            return {
                "available": available, "running": running,
                "error": self._setup_error or self._error or ("" if available else INSTALL_REQUIRED),
                "rtmp_port": self.rtmp_port, "hls_port": self.hls_port,
            }

    def read_source(self, room_id: str) -> dict:
        room_id = _room_id(room_id)
        if not self.reader_user or not self.reader_password:
            raise RuntimeError("Private MediaMTX reader credentials are unavailable.")
        authorization = base64.b64encode(f"{self.reader_user}:{self.reader_password}".encode()).decode()
        return {
            "url": f"http://127.0.0.1:{self.hls_port}/live/{room_id}/index.m3u8",
            "http_headers": {"Authorization": "Basic " + authorization},
        }

    def publish_details(self, room_id: str, publish_token: str, public_host: str) -> dict:
        room_id = _room_id(room_id)
        if not isinstance(publish_token, str) or not publish_token or len(publish_token) > 4096:
            raise ValueError("Invalid publish token")
        try:
            # public_host can also be the backend's HTTP origin. Its HTTP port
            # never replaces the RTMP listener's configured port.
            value = public_host.strip()
            if any(c.isspace() for c in value):
                raise ValueError("Invalid host")
            if "://" not in value and value.count(":") > 1 and not value.startswith("["):
                value = "[" + value + "]"
            parsed = urlsplit(value if "://" in value else "//" + value)
            host = parsed.hostname
            if (
                not host or parsed.username is not None or parsed.password is not None
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
                or parsed.scheme not in {"", "http", "https", "rtmp"}
                or not re.fullmatch(r"[A-Za-z0-9_.:-]+", host)
            ):
                raise ValueError("Invalid host")
            parsed.port
        except (AttributeError, TypeError, ValueError):
            raise ValueError("Invalid public ingest host") from None
        authority = f"[{host}]" if ":" in host else host
        server = f"rtmp://{authority}:{self.rtmp_port}/live"
        query = urlencode({"user": "publish-" + room_id, "pass": publish_token}, quote_via=quote)
        key = room_id + "?" + query
        return {"rtmp_publish_url": server + "/" + key, "rtmp_server": server, "stream_key": key}
