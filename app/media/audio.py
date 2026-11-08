"""从视频中提取音轨（素材整理的常用步骤）。"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Callable

from ..download.errors import DownloadCancelled
from ..download.ffmpeg_tools import ffmpeg_exe
from ..download.outputs import temporary_output, commit_output
from ..download.process import run_media

logger = logging.getLogger(__name__)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def extract_audio(
    source: Path,
    dest: Path,
    audio_format: str = "m4a",
    cancel=None,
    status: Callable[[str], None] | None = None,
) -> Path:
    """把视频音轨提取为 m4a（AAC）或 mp3；取消时抛出 DownloadCancelled。"""
    if cancel is not None and cancel.is_set():
        raise DownloadCancelled
    source = Path(source)
    dest = Path(dest)
    if not source.is_file():
        raise FileNotFoundError(f"视频文件不存在：{source}")
    dest.parent.mkdir(parents=True, exist_ok=True)

    command = [
        ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
        "-i", str(source), "-vn",
    ]
    if audio_format.lower() == "mp3":
        command += ["-c:a", "libmp3lame", "-q:a", "2"]
    else:
        command += ["-c:a", "aac", "-b:a", "192k"]
    temp = temporary_output(dest)
    command.append(str(temp))

    if status is not None:
        status("正在提取音轨…")
    try:
        run_media(command, cancel, timeout=1800)
        if not temp.exists() or not temp.stat().st_size:
            raise RuntimeError("没有提取到有效音轨")
        return commit_output(temp, dest)
    finally:
        temp.unlink(missing_ok=True)
