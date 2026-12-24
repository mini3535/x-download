"""Load optional parsers in their worker threads, never on a health probe."""
from __future__ import annotations

from importlib import import_module
from importlib.util import find_spec
from types import ModuleType


class Engine:
    def __init__(self, module: str, label: str):
        self.module = module
        self.label = label
        self.available = find_spec(module) is not None

    def load(self) -> ModuleType:
        try:
            engine = import_module(self.module)
        except (ImportError, OSError) as exc:
            self.available = False
            raise RuntimeError(f"{self.label} 未安装或加载失败，请检查依赖。") from exc
        self.available = True
        return engine


yt_dlp = Engine("yt_dlp", "yt-dlp")
streamlink = Engine("streamlink", "Streamlink")
