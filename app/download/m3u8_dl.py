"""HLS / DASH 下载：成功后提交，保留同名旧素材。"""
from __future__ import annotations
import re
from pathlib import Path
from .ffmpeg_tools import ffmpeg_exe
from .outputs import temporary_output, commit_output
from .process import run_media
_TIME = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")
_DURATION = re.compile(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)")
def _seconds(match):
    return int(match[1])*3600 + int(match[2])*60 + float(match[3])
def download_stream(url, dest: Path, headers=None, start=0.0, end=0.0, progress=None, cancel=None, mime=""):
    if end and end <= start:
        raise ValueError("时间终点必须晚于起点")
    temp = temporary_output(dest)
    command = [ffmpeg_exe(), '-hide_banner', '-nostdin', '-y', '-loglevel', 'info', '-rw_timeout', '30000000']
    if headers:
        command += ['-headers', ''.join(f'{k}: {v}\r\n' for k,v in headers.items() if v)]
    if start:
        command += ['-ss', f'{start:.3f}']
    if mime.split(';')[0].lower() in ('application/vnd.apple.mpegurl', 'application/x-mpegurl'):
        command += ['-f', 'hls']
    elif mime.split(';')[0].lower() == 'application/dash+xml':
        command += ['-f', 'dash']
    command += ['-i', url]
    if end:
        command += ['-t', f'{end-start:.3f}']
    command += ['-c', 'copy', str(temp)]
    duration = 0.0
    def line(text):
        nonlocal duration
        match = _DURATION.search(text)
        if match:
            duration = max(0, _seconds(match)-start)
        match = _TIME.search(text)
        if match and progress:
            progress(_seconds(match), end-start if end else duration)
    try:
        run_media(command, cancel, line, timeout=21600)
        if not temp.exists() or not temp.stat().st_size:
            raise RuntimeError('没有生成有效媒体文件')
        return commit_output(temp, dest)
    finally:
        temp.unlink(missing_ok=True)
