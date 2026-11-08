"""素材库导出：EDL / FCPXML 时间线，以及 ZIP 打包。"""

from __future__ import annotations

import logging
import re
import subprocess
import xml.sax.saxutils as saxutils
import zipfile
from pathlib import Path

from ..download.ffmpeg_tools import ffmpeg_exe
from ..download.outputs import temporary_output
from ..download.errors import DownloadCancelled

logger = logging.getLogger(__name__)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DURATION_RE = re.compile(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)")
_RESOLUTION_RE = re.compile(r"(\d{2,5})x(\d{2,5})")


def probe(path: Path) -> dict:
    """读取时长与分辨率，读不到时返回零值。"""
    try:
        result = subprocess.run(
            [ffmpeg_exe(), "-hide_banner", "-nostdin", "-i", str(path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=CREATE_NO_WINDOW,
            timeout=30,
        )
        text = result.stderr or ""
    except Exception:
        logger.debug("读取媒体信息失败：%s", path, exc_info=True)
        return {"duration": 0.0, "width": 0, "height": 0}

    duration = 0.0
    match = _DURATION_RE.search(text)
    if match:
        duration = int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))

    width = height = 0
    for line in text.splitlines():
        if "Video:" not in line:
            continue
        found = _RESOLUTION_RE.search(line)
        if found:
            w, h = int(found.group(1)), int(found.group(2))
            if w >= 240 and h >= 120:
                width, height = w, h
                break
    return {"duration": duration, "width": width, "height": height}


def _frames(seconds: float, fps: int) -> int:
    return int(round(max(0.0, seconds) * fps))


def _timecode(seconds: float, fps: int) -> str:
    frames = _frames(seconds, fps)
    total, ff = divmod(frames, fps)
    hh, rest = divmod(total, 3600)
    mm, ss = divmod(rest, 60)
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


def _rational(seconds: float, fps: int) -> str:
    return f"{_frames(seconds, fps)}/{fps}s"


def write_edl(paths: list[str | Path], dest: Path, fps: int = 30, title: str = "素材导出") -> Path:
    """生成 CMX3600 EDL：每段素材一条事件，可直接导入 Premiere / 达芬奇。"""
    dest = Path(dest)
    clips: list[tuple[Path, dict]] = []
    for raw in paths:
        path = Path(raw)
        if path.is_file():
            if path.resolve() == dest.resolve():
                raise ValueError("导出路径不能覆盖源素材")
            clips.append((path, probe(path)))
    if not clips:
        raise RuntimeError("没有可导出的视频文件")

    lines = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]
    record = 3600.0  # 01:00:00:00 起
    count = 0
    for path, info in clips:
        length = _frames(info["duration"], fps)
        if length <= 0:
            logger.warning("跳过无法读取时长的文件：%s", path)
            continue
        count += 1
        seconds = info["duration"]
        lines.append(
            f"{count:03d}  AX       V     C        "
            f"{_timecode(0.0, fps)} {_timecode(seconds, fps)} "
            f"{_timecode(record, fps)} {_timecode(record + seconds, fps)}"
        )
        lines.append(f"* FROM CLIP NAME: {path.name}")
        lines.append("")
        record += seconds
    if count == 0:
        raise RuntimeError("所有文件都没有读到时长")

    dest.parent.mkdir(parents=True, exist_ok=True)
    _atomic_text(dest,"\n".join(lines))
    return dest


def write_fcpxml(paths: list[str | Path], dest: Path, fps: int = 30, title: str = "素材导出") -> Path:
    """生成 FCPXML 1.9 时间线，Final Cut Pro / 剪映专业版可导入。"""
    dest = Path(dest)
    clips: list[tuple[Path, dict]] = []
    for raw in paths:
        path = Path(raw)
        if path.is_file():
            if path.resolve() == dest.resolve():
                raise ValueError("导出路径不能覆盖源素材")
            clips.append((path, probe(path)))
    if not clips:
        raise RuntimeError("没有可导出的视频文件")

    formats: dict[tuple[int, int], str] = {}
    format_lines: list[str] = []
    asset_lines: list[str] = []
    clip_lines: list[str] = []
    offset = 0.0
    usable = 0

    for index, (path, info) in enumerate(clips, 1):
        seconds = info["duration"]
        if seconds <= 0:
            logger.warning("跳过无法读取时长的文件：%s", path)
            continue
        width = info["width"] or 1920
        height = info["height"] or 1080
        key = (width, height)
        if key not in formats:
            format_id = f"r{len(formats) + 1}"
            formats[key] = format_id
            format_lines.append(
                f'    <format id="{format_id}" name="FFVideoFormat{height}p{fps}" '
                f'frameDuration="1/{fps}s" width="{width}" height="{height}"/>'
            )
        asset_id = f"a{usable + 1}"
        asset_lines.append(
            f'    <asset id="{asset_id}" name={saxutils.quoteattr(path.name)} start="0/1s" '
            f'duration="{_rational(seconds, fps)}" hasVideo="1" hasAudio="1" '
            f'format="{formats[key]}">\n'
            f'      <media-rep kind="original-media" src={saxutils.quoteattr(path.resolve().as_uri())}/>\n'
            f"    </asset>"
        )
        clip_lines.append(
            f'            <asset-clip name={saxutils.quoteattr(path.stem)} '
            f'offset="{_rational(offset, fps)}" duration="{_rational(seconds, fps)}" '
            f'ref="{asset_id}" start="0/1s"/>'
        )
        offset += seconds
        usable += 1

    if usable == 0:
        raise RuntimeError("所有文件都没有读到时长")
    first_format = next(iter(formats.values()))

    body = "\n".join(
        [
            '<?xml version="1.0" encoding="UTF-8"?>',
            "<!DOCTYPE fcpxml>",
            '<fcpxml version="1.9">',
            "  <resources>",
            *format_lines,
            *asset_lines,
            "  </resources>",
            "  <library>",
            '    <event name="素材导出">',
            '      <project name="素材导出">',
            f'        <sequence format="{first_format}" duration="{_rational(offset, fps)}" tcStart="0/1s">',
            "          <spine>",
            *clip_lines,
            "          </spine>",
            "        </sequence>",
            "      </project>",
            "    </event>",
            "  </library>",
            "</fcpxml>",
            "",
        ]
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    _atomic_text(dest,body)
    return dest


def pack_zip(paths: list[str | Path], dest: Path, cancel=None) -> Path:
    """把选中的文件/文件夹打包成 ZIP，重名自动加后缀。"""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if any(Path(raw).is_file() and Path(raw).resolve() == dest.resolve() for raw in paths):
        raise ValueError("打包路径不能覆盖源素材")
    temp = temporary_output(dest)
    used: set[str] = set()
    count = 0
    try:
        with zipfile.ZipFile(temp,"w",zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
            for raw in paths:
                path = Path(raw)
                if path.is_dir():
                    files = (child for child in sorted(path.rglob("*")) if child.is_file())
                elif path.is_file():
                    files = [path]
                else:
                    continue
                for file in files:
                    if cancel is not None and cancel.is_set():
                        raise DownloadCancelled()
                    if file.resolve() in {dest.resolve(),temp.resolve()}:
                        continue
                    arcname = file.relative_to(path.parent).as_posix()
                    if arcname in used:
                        arcname = f"{file.parent.name}/{file.name}"
                    index = 1
                    while arcname in used:
                        index += 1
                        arcname = f"{file.stem}_{index}{file.suffix}"
                    used.add(arcname)
                    with file.open("rb") as source, archive.open(arcname,"w",force_zip64=True) as output:
                        while chunk := source.read(1024*1024):
                            if cancel is not None and cancel.is_set():
                                raise DownloadCancelled()
                            output.write(chunk)
                    count += 1
        if not count:
            raise RuntimeError("选中的素材没有可打包的文件")
        temp.replace(dest)
        return dest
    finally:
        temp.unlink(missing_ok=True)

def _atomic_text(dest, content):
    temp = temporary_output(dest)
    try:
        temp.write_text(content,encoding="utf-8")
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)
