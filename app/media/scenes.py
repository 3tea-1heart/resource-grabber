"""镜头切分：用 ffmpeg 场景检测把长视频拆成独立片段。"""

from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path
from typing import Callable

from ..download.errors import DownloadCancelled
from ..download.ffmpeg_tools import ffmpeg_exe
from ..download.outputs import temporary_output, commit_output
from ..download.process import run_media

logger = logging.getLogger(__name__)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DURATION_RE = re.compile(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)")
_PTS_RE = re.compile(r"pts_time:([0-9.]+)")


def detect_shots(
    source: Path,
    threshold: float = 0.32,
    status: Callable[[str], None] | None = None,
    cancel=None,
) -> tuple[float, list[float]]:
    """返回 (总时长, 切换点时间列表)。"""
    command = [
        ffmpeg_exe(), "-hide_banner", "-nostdin", "-i", str(source),
        "-filter:v", f"select='gt(scene,{threshold:.2f})',showinfo",
        "-f", "null", "-",
    ]
    duration = 0.0
    cuts: list[float] = []
    def line(text):
        nonlocal duration
        match = _DURATION_RE.search(text)
        if match:
            duration = int(match[1])*3600 + int(match[2])*60 + float(match[3])
        found = _PTS_RE.search(text)
        if found and float(found[1]) > 0.25:
            cuts.append(float(found[1]))
            if status and len(cuts) % 10 == 0:
                status(f"已检测到 {len(cuts)} 个镜头切换")
    run_media(command, cancel, line, timeout=21600)

    return duration, cuts


def _segments(duration: float, cuts: list[float], min_len: float, max_segments: int) -> list[tuple[float, float]]:
    points = [0.0] + sorted(c for c in cuts if 0.25 < c < duration - 0.05) + [duration]
    segments: list[tuple[float, float]] = []
    start = 0.0
    for point in points[1:]:
        if point - start < min_len:
            continue
        segments.append((start, point))
        start = point
    if start < duration - 0.05:
        if segments:
            segments[-1] = (segments[-1][0], duration)
        else:
            segments = [(0.0, duration)]
    if not segments:
        segments = [(0.0, duration)]
    if len(segments) > max_segments:
        segments = segments[: max_segments - 1] + [(segments[max_segments - 1][0], duration)]
    return segments


def split_scenes(
    source: Path,
    outdir: Path,
    threshold: float = 0.32,
    min_len: float = 1.2,
    max_segments: int = 80,
    progress: Callable[[float, float], None] | None = None,
    status: Callable[[str], None] | None = None,
    cancel=None,
) -> Path:
    """按镜头拆分视频，片段输出到 outdir，返回 outdir。"""
    source = Path(source)
    outdir = Path(outdir)
    if status:
        status("正在分析镜头切换…")
    duration, cuts = detect_shots(source, threshold, status, cancel)
    if duration <= 0:
        raise RuntimeError("读不到视频时长，无法切分")
    if cancel is not None and cancel.is_set():
        raise DownloadCancelled()

    segments = _segments(duration, cuts, min_len, max_segments)
    outdir.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    total = len(segments)
    for index, (start, end) in enumerate(segments, 1):
        if cancel is not None and cancel.is_set():
            raise DownloadCancelled()
        dest = outdir / f"{source.stem}_{index:03d}.mp4"
        temp = temporary_output(dest)
        command = [ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                   "-ss", f"{start:.3f}", "-i", str(source), "-t", f"{end-start:.3f}",
                   "-c", "copy", "-avoid_negative_ts", "make_zero", str(temp)]
        try:
            run_media(command, cancel, timeout=1800)
            if not temp.exists() or not temp.stat().st_size:
                raise RuntimeError("镜头切分未生成有效片段")
            dest = commit_output(temp, dest)
        finally:
            temp.unlink(missing_ok=True)
        outputs.append(dest)
        if progress:
            progress(index, total)
        if status:
            status(f"已切分 {index}/{total} 段")
    if not outputs:
        raise RuntimeError("镜头切分没有生成任何片段")
    return outdir
