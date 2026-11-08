"""零散工具函数。"""

from __future__ import annotations

import re
import math
from urllib.parse import urlparse

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_filename(name: str, max_len: int = 80) -> str:
    cleaned = _INVALID_CHARS.sub("_", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned[:max_len] or "未命名").strip()


def site_name(url: str) -> str:
    host = urlparse(url).netloc.lower()
    if not host:
        return "其他"
    host = host.split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    return safe_filename(host, 40)


def human_size(size: int) -> str:
    if size <= 0:
        return "-"
    units = ["B", "KB", "MB", "GB"]
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def parse_timecode(text: str) -> float:
    """把 90 / 1:30 / 00:01:30 解析成秒。"""
    raw = (text or "").strip()
    if not raw:
        return 0.0
    parts = raw.split(":")
    try:
        numbers = [float(part) for part in parts]
    except ValueError:
        raise ValueError("时间格式应为秒数、分:秒或时:分:秒") from None
    if len(numbers) > 3 or any(not math.isfinite(n) or n < 0 for n in numbers):
        raise ValueError("时间必须为有限的非负数，最多三段")
    if len(numbers) > 1 and any(n >= 60 for n in numbers[1:]):
        raise ValueError("分、秒字段必须小于 60")
    seconds = 0.0
    for number in numbers:
        seconds = seconds * 60 + number
    return max(0.0, seconds)
