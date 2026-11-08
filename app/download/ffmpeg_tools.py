"""定位可用的 ffmpeg 可执行文件。"""

from __future__ import annotations

import shutil
import sys
from functools import lru_cache
from pathlib import Path


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parents[2]


@lru_cache(maxsize=1)
def ffmpeg_exe() -> str:
    """优先级：sidecar 目录 → PATH → imageio-ffmpeg 内置二进制。"""
    sidecar = _base_dir() / "sidecar" / "ffmpeg.exe"
    if sidecar.exists():
        return str(sidecar)

    found = shutil.which("ffmpeg")
    if found:
        return found

    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def has_ffmpeg() -> bool:
    try:
        return bool(ffmpeg_exe())
    except Exception:
        return False
