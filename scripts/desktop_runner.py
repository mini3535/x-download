"""Run the local service or the setup wizard with the packaged interpreter."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import threading
import webbrowser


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

    host = "127.0.0.1"
    _, port, auto_open = bootstrap.load_app_config()
    if not 1 <= port <= 65535:
        raise SystemExit("请将 config/app.yaml 中的端口设为 1 到 65535 之间的整数。")
    if not bootstrap.APP_CONFIG.exists():
        bootstrap.save_app_config(host, port, auto_open)

    class DesktopServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started and not self.should_exit:
                print(port, file=ready, flush=True)
                if auto_open and not args.no_browser:
                    webbrowser.open(f"http://{host}:{port}/")

    server = DesktopServer(uvicorn.Config(
        app, host=host, port=port, access_log=False, server_header=False,
        timeout_graceful_shutdown=5,
    ))
    if args.managed:
        # A private pipe also closes if the launcher crashes. No PID files or ps.
        def stop_on_eof():
            os.read(sys.stdin.fileno(), 1)
            server.should_exit = True

        threading.Thread(target=stop_on_eof, daemon=True).start()
    server.run()
    if not server.started and not server.should_exit:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
