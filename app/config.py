"""应用级路径与配置读写。"""

from __future__ import annotations

import json
import os
from pathlib import Path

APP_NAME = "ResourceGrabber"
APP_TITLE = "素材捕捉器"
APP_VERSION = "2026.11.09.2"

DEFAULT_SETTINGS: dict = {
    "browser_key": "",
    "output_dir": "",
    "workers": 3,
    "video_quality": "best",
    "audio_format": "original",
    "image_min_width": 0,
    "image_min_height": 0,
    "image_format": "original",
    "theme": "dark",
    "timeline_fps": 30,
    "media_output_format": "original",
    "image_resize_width": 0,
    "image_resize_height": 0,
    "library_page_size": 60,
    "library_sort": "recent",
}


def app_data_dir() -> Path:
    """程序数据目录（配置、浏览器工作区、日志）。"""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    path = Path(base) / APP_NAME
    (path / "logs").mkdir(parents=True, exist_ok=True)
    return path


def profile_dir(browser_key: str) -> Path:
    """每个浏览器一个独立工作区，保证登录态长期保留。"""
    path = app_data_dir() / "profiles" / browser_key
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_output_dir() -> str:
    return str(Path.home() / "Documents" / "素材库")


def load_settings() -> dict:
    settings = dict(DEFAULT_SETTINGS)
    settings["output_dir"] = default_output_dir()
    file = app_data_dir() / "settings.json"
    if file.exists():
        try:
            settings.update(json.loads(file.read_text("utf-8")))
        except Exception:
            pass
    if not settings.get("output_dir"):
        settings["output_dir"] = default_output_dir()
    return settings


def save_settings(settings: dict) -> None:
    path = app_data_dir() / "settings.json"
    temp = path.with_suffix(".tmp")
    temp.write_text(
        json.dumps(settings, ensure_ascii=False, indent=2), "utf-8"
    )
    temp.replace(path)
