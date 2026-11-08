"""直连文件下载（图片、单个音视频文件）。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

import httpx

from .errors import DownloadCancelled, UA
from .outputs import temporary_output, commit_output

ProgressFn = Callable[[int, int], None]


def download_file(
    url: str,
    dest: Path,
    headers: dict | None = None,
    progress: ProgressFn | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    request_headers = {"User-Agent": UA}
    request_headers.update({k: v for k, v in (headers or {}).items() if v})

    dest.parent.mkdir(parents=True, exist_ok=True)
    if cancel is not None and cancel.is_set():
        raise DownloadCancelled()
    temp = temporary_output(dest)

    try:
        with httpx.Client(follow_redirects=True, timeout=30.0) as client:
            with client.stream("GET", url, headers=request_headers) as response:
                response.raise_for_status()
                total = int(response.headers.get("content-length") or 0)
                done = 0
                with temp.open("wb") as handle:
                    for chunk in response.iter_bytes(64 * 1024):
                        if cancel is not None and cancel.is_set():
                            raise DownloadCancelled()
                        handle.write(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done, total)
        if cancel is not None and cancel.is_set():
            temp.unlink(missing_ok=True)
            raise DownloadCancelled()
        return commit_output(temp, dest)
    finally:
        temp.unlink(missing_ok=True)



def guess_extension(url: str, content_type: str = "") -> str:
    path = url.split("?", 1)[0]
    suffix = Path(path).suffix.lower()
    if suffix and len(suffix) <= 6:
        return suffix
    mapping = {
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "image/avif": ".avif",
        "video/mp4": ".mp4",
        "audio/mpeg": ".mp3",
    }
    return mapping.get(content_type.split(";")[0].strip().lower(), ".bin")
