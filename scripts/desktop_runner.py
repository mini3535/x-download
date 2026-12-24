"""Run the local service or the setup wizard with the packaged interpreter."""
from __future__ import annotations

import argparse
import errno
import http.client
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
import webbrowser


# Exit codes shared with XDownloadLauncher.swift. A duplicate owns no server.
ALREADY_RUNNING = 10
PORT_BUSY = 11
HOST = "127.0.0.1"


def is_desktop_service(port: int) -> bool:
    """Probe only the configured loopback address, without redirects or proxies."""
    connection = http.client.HTTPConnection(HOST, port, timeout=0.75)
    try:
        connection.request("GET", "/api/health")
        with connection.getresponse() as response:
            if response.status != 200:
                return False
            data = json.loads(response.read(4096))
        return (isinstance(data, dict) and data.get("ok") is True
                and all(isinstance(data.get(key), bool) for key in
                        ("yt_dlp", "streamlink", "douk_downloader", "ffmpeg")))
    except (OSError, http.client.HTTPException, ValueError):
        return False
    finally:
        connection.close()


def existing_service(port: int, open_browser: bool) -> bool:
    # A copy launched concurrently may have bound its socket but not yet
    # entered the event loop. Give it a short time to respond.
    for attempt in range(3):
        if attempt:
            time.sleep(0.15)
        if is_desktop_service(port):
            print(f"x-download 已在运行，复用 http://{HOST}:{port}/", file=sys.stderr)
            if open_browser:
                webbrowser.open(f"http://{HOST}:{port}/")
            return True
    return False


def prepare_data() -> None:
    os.umask(0o077)
    os.environ["XDOWNLOAD_BUNDLED"] = "1"
    os.environ["XDOWNLOAD_INVITE_MODE"] = "0"
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from backend.paths import CONFIG_DIR, DATA_ROOT, DOWNLOAD_DIR, ROOT

    for folder in (CONFIG_DIR, DOWNLOAD_DIR, DATA_ROOT / "vendor-volume"):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.environ["PATH"] = str(ROOT.parent / "bin") + os.pathsep + os.environ.get("PATH", "")
    os.chdir(DATA_ROOT)
    # Standalone OpenSSL may have no default CA file on a fresh Mac.
    import certifi
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--configure", action="store_true")
    parser.add_argument("--managed", action="store_true", help="Stop on launcher pipe EOF")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    prepare_data()
    from scripts import bootstrap

    if args.configure:
        bootstrap.prompt_cookies(reconfigure=True)
        return

    # Only the ready message goes to stdout. Logs go to the launcher's log file.
    ready = sys.stdout
    sys.stdout = sys.stderr
    import uvicorn
    from backend.server import app

    _, port, auto_open = bootstrap.load_app_config()
    if not 1 <= port <= 65535:
        raise SystemExit("请将 config/app.yaml 中的端口设为 1 到 65535 之间的整数。")
    if not bootstrap.APP_CONFIG.exists():
        bootstrap.save_app_config(HOST, port, auto_open)

    class DesktopServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started and not self.should_exit:
                print(f"x-download 正在监听 http://{HOST}:{port}/", file=sys.stderr)
                print(port, file=ready, flush=True)
                if auto_open and not args.no_browser:
                    webbrowser.open(f"http://{HOST}:{port}/")

    server = DesktopServer(uvicorn.Config(
        app, host=HOST, port=port, access_log=False, server_header=False,
        timeout_graceful_shutdown=5,
    ))
    # Reserve the port once. Closing a probe socket and then asking Uvicorn to
    # bind it again would race a second copy launched from the disk image.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((HOST, port))
            listener.listen(socket.SOMAXCONN)
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            listener.close()
            if existing_service(port, auto_open and not args.no_browser):
                raise SystemExit(ALREADY_RUNNING if args.managed else 0) from None
            print(f"端口 {port} 已被占用，未检测到可用的 x-download 服务。", file=sys.stderr)
            raise SystemExit(PORT_BUSY) from None

        if args.managed:
            # Only the owning launcher can stop this server through its pipe.
            def stop_on_eof():
                os.read(sys.stdin.fileno(), 1)
                server.should_exit = True

            threading.Thread(target=stop_on_eof, daemon=True).start()
        server.run(sockets=[listener])
    if not server.started and not server.should_exit:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
