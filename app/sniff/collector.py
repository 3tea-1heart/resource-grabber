"""资源嗅探：合并网络事件与页面 Hook 的结果。"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

_VIDEO_EXT = {".mp4", ".webm", ".mkv", ".mov", ".m3u8", ".mpd", ".flv"}
_AUDIO_EXT = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus"}
_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".bmp"}
# TS 分片不单独列出；DASH 轨道保留并引导到完整页面解析。
_FRAGMENT_EXT = {".ts", ".m4s", ".cmfv", ".cmfa"}


@dataclass
class Resource:
    url: str
    kind: str            # video / audio / image
    mime: str = ""
    size: int = 0
    source: str = "network"
    note: str = ""
    page_url: str = ""
    page_title: str = ""
    title: str = ""
    width: int = 0
    height: int = 0

    @property
    def is_stream(self) -> bool:
        lower = self.url.split("?", 1)[0].lower()
        return self.note == "stream" or lower.endswith((".m3u8", ".mpd"))


def _ext(url: str) -> str:
    return os.path.splitext(urlparse(url).path)[1].lower()


def classify(url: str, mime: str, resource_type: str = "") -> tuple[str, str] | None:
    """返回 (类型, 备注)；无法识别时返回 None。"""
    if url.startswith("blob:"):
        return ("audio" if mime.startswith("audio/") else "video", "blob")
    if url.endswith("#mse"):
        return ("audio" if mime.startswith("audio/") else "video", "blob")
    if not url or url.startswith(("data:", "javascript:")):
        return None
    ext = _ext(url)
    if ext in {".m4s", ".cmfv", ".cmfa"}:
        audio=(mime or "").lower().startswith("audio/") or ext==".cmfa" or bool(re.search(r"(?:^|[^0-9])302(?:16|32|80|50|51|52)(?:[^0-9]|$)",url))
        return ("audio" if audio else "video","track")
    if ext in _FRAGMENT_EXT:
        return None

    mime_lower = (mime or "").lower()
    if mime_lower == "blob":
        return ("video", "blob")

    if ext in _VIDEO_EXT or mime_lower.startswith("video/"):
        note = "stream" if ext in {".m3u8", ".mpd"} else ""
        return ("video", note)
    if mime_lower in {"application/vnd.apple.mpegurl", "application/x-mpegurl", "application/dash+xml"}:
        return ("video", "stream")
    if ext in _AUDIO_EXT or mime_lower.startswith("audio/"):
        return ("audio", "")
    if ext in _IMAGE_EXT or mime_lower.startswith("image/"):
        return ("image", "")
    if resource_type == "Image":
        return ("image", "")
    if resource_type == "Media" and mime_lower.startswith("video"):
        return ("video", "")
    return None


class Collector:
    """绑定单个标签页会话，负责去重与回调。"""

    def __init__(self, on_resource: Callable[[Resource], None]) -> None:
        self._on_resource = on_resource
        self._seen: set[str] = set()
        self._session_id: str | None = None
        self.page_url = ""
        self.page_title = ""

    def bind(self, session_id: str, page_url: str, page_title: str) -> None:
        self._session_id = session_id
        self.page_url = page_url
        self.page_title = page_title
        self._seen.clear()

    def clear(self) -> None:
        self._seen.clear()

    def _emit(self, resource: Resource) -> None:
        if resource.url in self._seen:
            return
        self._seen.add(resource.url)
        resource.page_url = self.page_url
        resource.page_title = self.page_title
        try:
            self._on_resource(resource)
        except Exception:
            logger.exception("资源回调失败")

    def handle_event(self, message: dict) -> None:
        if message.get("sessionId") != self._session_id:
            return
        if message.get("method") != "Network.responseReceived":
            return
        params = message.get("params", {})
        response = params.get("response", {})
        url = response.get("url", "")
        mime = response.get("mimeType", "")
        decided = classify(url, mime, params.get("type", ""))
        if not decided:
            return
        kind, note = decided
        headers = {str(k).lower(): v for k, v in response.get("headers", {}).items()}
        try:
            size = int(headers.get("content-length") or 0)
        except (TypeError, ValueError):
            size = 0
        self._emit(Resource(url=url, kind=kind, mime=mime, size=size, source="network", note=note))

    def merge_hook_items(self, items: list[dict]) -> None:
        for item in items:
            url = item.get("url", "")
            decided = classify(url, item.get("mime", ""))
            if not decided:
                continue
            kind, note = decided
            if note == "blob" and item.get("kind") == "audio":
                kind = "audio"
            self._emit(
                Resource(url=url, kind=kind, mime=item.get("mime", ""), source="hook", note=item.get("note") or note,
                         title=item.get("title", ""),width=int(item.get("width") or 0),height=int(item.get("height") or 0))
            )
