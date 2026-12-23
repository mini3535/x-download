"""Locate the same FFmpeg executable for startup, diagnostics and downloads."""
from __future__ import annotations

import shutil
from functools import lru_cache


@lru_cache(maxsize=1)
def ffmpeg_path() -> str | None:
    system_binary = shutil.which("ffmpeg")
    if system_binary:
        return system_binary
    try:
        from imageio_ffmpeg import get_ffmpeg_exe

        return shutil.which(get_ffmpeg_exe())
    except (ImportError, OSError, RuntimeError):
        return None
