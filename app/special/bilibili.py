"""B站特化：抓取弹幕并转成 .ass 字幕，可直接拖进剪辑软件。"""

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import httpx

from ..download.errors import DownloadCancelled, UA
from ..utils import safe_filename
from ..download.outputs import temporary_output, commit_output

logger = logging.getLogger(__name__)

_API_VIEW = "https://api.bilibili.com/x/web-interface/view"
_COMMENT = "https://comment.bilibili.com/{cid}.xml"
_BV_RE = re.compile(r"BV[0-9A-Za-z]{10}")
_AV_RE = re.compile(r"av(\d+)", re.IGNORECASE)
_MAX_COMMENTS = 3000


def is_bilibili(url: str) -> bool:
    host = urlparse(url).netloc.lower().split(":")[0]
    return "bilibili.com" in host or "b23.tv" in host


def _xml_text(url: str, params: dict | None, headers: dict, timeout: float = 20.0) -> str:
    with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers) as client:
        response = client.get(url, params=params)
        response.raise_for_status()
        return response.text


def _identifiers(url: str, headers: dict) -> dict:
    """从长链接或 b23.tv 短链里解析出 bvid / aid。"""
    if "b23.tv" in urlparse(url).netloc.lower():
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True, headers=headers) as client:
                url = str(client.get(url).url)
        except Exception:
            logger.debug("展开短链失败：%s", url, exc_info=True)
    found = _BV_RE.search(url)
    if found:
        return {"bvid": found.group(0)}
    found = _AV_RE.search(url)
    if found:
        return {"aid": found.group(1)}
    raise RuntimeError("链接里没有找到 BV 号或 av 号")


def _parse(xml: str) -> list[tuple[float, int, int, int, str]]:
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return []
    comments: list[tuple[float, int, int, int, str]] = []
    for node in root.findall("d"):
        parts = (node.get("p") or "").split(",")
        if len(parts) < 4:
            continue
        text = (node.text or "").strip()
        if not text:
            continue
        try:
            seconds = float(parts[0])
            mode = int(float(parts[1]))
            size = int(float(parts[2]) or 25)
            color = int(parts[3])
        except ValueError:
            continue
        comments.append((seconds, mode, size, color, text))
    comments.sort(key=lambda item: item[0])
    return comments[:_MAX_COMMENTS]


_ASS_HEADER = """[Script Info]
Title: Bilibili Danmaku
ScriptType: v4.00+
WrapStyle: 2
PlayResX: 1920
PlayResY: 1080
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Danmaku,Microsoft YaHei,48,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _stamp(seconds: float) -> str:
    total = int(round(max(0.0, seconds) * 100))
    hours = total // 360000
    minutes = (total % 360000) // 6000
    secs = (total % 6000) // 100
    centis = total % 100
    return f"{hours}:{minutes:02d}:{secs:02d}.{centis:02d}"


def _colour(value: int) -> str:
    red = (value >> 16) & 0xFF
    green = (value >> 8) & 0xFF
    blue = value & 0xFF
    return f"&H{blue:02X}{green:02X}{red:02X}&"


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", " ")


def _to_ass(comments: list[tuple[float, int, int, int, str]]) -> str:
    lines: list[str] = [_ASS_HEADER]
    lanes = 12
    for index, (seconds, mode, size, color, text) in enumerate(comments):
        colour = _colour(color)
        lane = index % lanes
        if mode in (1, 2, 3):  # 滚动弹幕
            width = max(120, len(text) * 42)
            y = 20 + lane * 60
            duration = 8.0
            effect = f"{{\\move(1920,{y},-{width},{y})\\c{colour}}}"
            lines.append(
                f"Dialogue: 0,{_stamp(seconds)},{_stamp(seconds + duration)},Danmaku,,0,0,0,,{effect}{_escape(text)}"
            )
        elif mode == 5:  # 顶部弹幕
            y = 20 + lane * 60
            effect = f"{{\\an8\\pos(960,{y})\\c{colour}}}"
            lines.append(
                f"Dialogue: 0,{_stamp(seconds)},{_stamp(seconds + 4)},Danmaku,,0,0,0,,{effect}{_escape(text)}"
            )
        else:  # 底部弹幕
            y = 1060 - lane * 60
            effect = f"{{\\an2\\pos(960,{y})\\c{colour}}}"
            lines.append(
                f"Dialogue: 0,{_stamp(seconds)},{_stamp(seconds + 4)},Danmaku,,0,0,0,,{effect}{_escape(text)}"
            )
    return "\n".join(lines) + "\n"


def fetch_danmaku(
    url: str,
    outdir: Path,
    headers: dict | None = None,
    progress: Callable[[float, float], None] | None = None,
    cancel=None,
) -> Path:
    """下载 B站弹幕并转成 .ass，返回 ass 文件路径。"""
    request_headers = {"User-Agent": UA, "Referer": "https://www.bilibili.com/"}
    if headers:
        request_headers.update({key: value for key, value in headers.items() if value})
    if cancel is not None and cancel.is_set():
        raise DownloadCancelled()

    params = _identifiers(url, request_headers)
    payload = _xml_text(_API_VIEW, params, request_headers)
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        raise RuntimeError("B站接口返回内容无法解析") from None
    if data.get("code") != 0:
        raise RuntimeError(f"B站接口返回：{data.get('message') or data.get('code')}")
    info = data.get("data") or {}
    pages = info.get("pages") or []
    cid = pages[0].get("cid") if pages else info.get("cid")
    if not cid:
        raise RuntimeError("没有拿到弹幕编号 cid")
    title = str(info.get("title") or "B站弹幕")
    if progress:
        progress(0.3, 1.0)
    if cancel is not None and cancel.is_set():
        raise DownloadCancelled()

    xml = _xml_text(_COMMENT.format(cid=cid), None, request_headers)
    if progress:
        progress(1.0, 1.0)
    comments = _parse(xml)
    if not comments:
        raise RuntimeError("该视频没有弹幕，或弹幕已被关闭")

    outdir.mkdir(parents=True, exist_ok=True)
    dest = outdir / f"{safe_filename(title, 60)}.danmaku.ass"
    temp = temporary_output(dest)
    temp.write_text(_to_ass(comments), encoding="utf-8")
    return commit_output(temp, dest)
