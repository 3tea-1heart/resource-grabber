"""站点解析下载：yt-dlp 作为通用解析核心。"""

from __future__ import annotations

import threading
import tempfile
import json
import datetime
from pathlib import Path
from typing import Callable

import yt_dlp

from .errors import DownloadCancelled
from .ffmpeg_tools import ffmpeg_exe


def _format_spec(quality: str, audio_format: str, prefer_avc: bool = True) -> str:
    if audio_format != "original":
        return "bestaudio[acodec^=mp4a]/bestaudio/best"
    if quality == "best":
        if prefer_avc:
            # 优先 H.264 + AAC：Premiere / 达芬奇 / 剪映的兼容性最好
            return "bestvideo[vcodec^=avc1]+bestaudio[acodec^=mp4a]/bestvideo*+bestaudio/best"
        return "bestvideo*+bestaudio/best"
    try:
        height = int(quality)
    except ValueError:
        height = 0
    if height <= 0:
        return "bestvideo*+bestaudio/best"
    if prefer_avc:
        return (
            f"bestvideo[height<={height}][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
            f"bestvideo[height<={height}]+bestaudio/best[height<={height}]"
        )
    return f"bestvideo[height<={height}]+bestaudio/best[height<={height}]"


def download(
    url: str,
    outdir: Path,
    quality: str = "best",
    audio_format: str = "original",
    headers: dict | None = None,
    cookie_file: Path | None = None,
    progress: Callable[[float, float], None] | None = None,
    cancel: threading.Event | None = None,
    prefer_avc: bool = True,
    subtitles: bool = False,
) -> Path:
    outdir.mkdir(parents=True, exist_ok=True)
    # 每次解析独立落盘，重试与并发不会覆盖旧文件或误认其他任务产物。
    outdir = Path(tempfile.mkdtemp(prefix="解析_", dir=outdir))
    final_paths: list[str] = []

    def finished(filename: str) -> None:
        final_paths.append(str(filename))

    def hook(status: dict) -> None:
        if cancel is not None and cancel.is_set():
            raise DownloadCancelled()
        if not progress:
            return
        if status.get("status") == "downloading":
            total = status.get("total_bytes") or status.get("total_bytes_estimate") or 0
            done = status.get("downloaded_bytes") or 0
            progress(done, total)

    options: dict = {
        "outtmpl": str(outdir / "%(title).120s.%(ext)s"),
        "format": _format_spec(quality, audio_format, prefer_avc),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "overwrites": False,
        "post_hooks": [finished],
        "windowsfilenames": True,
        "ffmpeg_location": ffmpeg_exe(),
        "progress_hooks": [hook],
        "socket_timeout": 25,
        "retries": 3,
    }
    if headers:
        options["http_headers"] = {k: v for k, v in headers.items() if v}
    if cookie_file:
        options["cookiefile"] = str(cookie_file)
    if subtitles:
        options["writesubtitles"] = True
        options["writeautomaticsub"] = True
        options["subtitleslangs"] = ["zh-Hans", "zh-CN", "zh-Hant", "zh", "en"]
        options["subtitlesformat"] = "srt/best"
    if audio_format != "original":
        options["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": audio_format, "preferredquality": "0"}
        ]

    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            if cancel is not None and cancel.is_set():
                raise DownloadCancelled()
            info = ydl.extract_info(url, download=True) or {}
            metadata = {key: info.get(key) for key in ("id", "title", "uploader", "webpage_url", "duration", "extractor_key")}
            metadata.update(saved=datetime.datetime.now().isoformat(), quality=quality, audio_format=audio_format)
            (outdir / "来源信息.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        if cancel is not None and cancel.is_set():
            raise DownloadCancelled() from None
        raise

    # 优先采用处理后的准确路径，仅在独立任务目录里做兼容回退。
    for raw in reversed(final_paths):
        path = Path(raw)
        if path.is_file() and path.stat().st_size:
            return path
    sidecars = {".srt", ".vtt", ".ass", ".lrc", ".sbv", ".json", ".description", ".info.json"}
    fresh = [
        path
        for path in outdir.iterdir()
        if path.is_file()
        and not path.name.endswith(".part")
        and path.suffix.lower() not in sidecars
    ]
    if not fresh:
        raise RuntimeError("解析完成但没有生成文件")
    if len(fresh) != 1:
        raise RuntimeError(f"解析产生多个媒体文件，请在任务目录检查：{outdir}")
    return fresh[0]


def probe(url: str, cookie_file: Path | None = None, headers: dict | None = None) -> dict:
    """只解析不下载，返回标题/时长/可用格式，用于界面提示。"""
    options: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 25,
        "retries": 3,
    }
    if headers:
        options["http_headers"] = headers
    if cookie_file:
        options["cookiefile"] = str(cookie_file)
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=False)
    return {
        "title": info.get("title", ""),
        "duration": info.get("duration") or 0,
        "uploader": info.get("uploader", ""),
        "heights": sorted({f.get("height") for f in info.get("formats", []) if f.get("height")}, reverse=True),
        "extractor": info.get("extractor_key", ""),
    }
