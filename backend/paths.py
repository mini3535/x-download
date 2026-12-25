import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOUK_VENDOR = ROOT / "vendor" / "TikTokDownloader"
WEB = ROOT / "web"
VENV_DIR = ROOT / ".venv"

# The signed app may be running from a read-only disk image.
BUNDLED = os.environ.get("XDOWNLOAD_BUNDLED") == "1"
DATA_ROOT = ROOT
if BUNDLED:
    if os.name == "nt":
        default = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "x-download"
    else:
        default = Path.home() / "Library" / "Application Support" / "x-download"
    DATA_ROOT = Path(os.environ.get("XDOWNLOAD_USER_DATA") or default).expanduser().resolve()

CONFIG_DIR = DATA_ROOT / "config"
COOKIES_FILE = CONFIG_DIR / "cookies.yaml"
COOKIES_EXAMPLE = CONFIG_DIR / "cookies.example.yaml"
APP_CONFIG = CONFIG_DIR / "app.yaml"
YTDLP_COOKIES = CONFIG_DIR / "ytdlp_cookies.txt"
DOWNLOAD_DIR = DATA_ROOT / "download"
