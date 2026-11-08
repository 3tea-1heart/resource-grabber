"""在 Windows 上发现本机 Chromium 系浏览器。"""

from __future__ import annotations

import os
import string
from dataclasses import dataclass
from pathlib import Path

try:
    import winreg
except ImportError:  # 非 Windows 环境下退化为纯路径探测
    winreg = None


@dataclass(frozen=True)
class BrowserInfo:
    key: str
    name: str
    path: str


# key, 显示名, 注册表 exe 名, 常见安装路径
_CANDIDATES: list[tuple[str, str, str, list[str]]] = [
    ("360se", "360 安全浏览器（极速内核）", "360se.exe", [r"%ProgramFiles(x86)%\360\360se6\Application\360se.exe",r"%LOCALAPPDATA%\360se6\Application\360se.exe"]),
    ("sogou", "搜狗浏览器（Chromium 内核）", "SogouExplorer.exe", [r"%ProgramFiles(x86)%\SogouExplorer\SogouExplorer.exe"]),
    (
        "chrome",
        "Google Chrome",
        "chrome.exe",
        [
            r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
            r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
            r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
        ],
    ),
    (
        "edge",
        "Microsoft Edge",
        "msedge.exe",
        [
            r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
            r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
        ],
    ),
    (
        "brave",
        "Brave",
        "brave.exe",
        [
            r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
            r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe",
        ],
    ),
    (
        "vivaldi",
        "Vivaldi",
        "vivaldi.exe",
        [r"%LOCALAPPDATA%\Vivaldi\Application\vivaldi.exe"],
    ),
    (
        "360",
        "360 极速浏览器",
        "360chrome.exe",
        [r"%LOCALAPPDATA%\360Chrome\Chrome\Application\360chrome.exe"],
    ),
    (
        "qqbrowser",
        "QQ 浏览器",
        "QQBrowser.exe",
        [r"%LOCALAPPDATA%\Tencent\QQBrowser\QQBrowser.exe"],
    ),
    (
        "chromium",
        "Chromium",
        "chrome.exe",
        [r"%LOCALAPPDATA%\Chromium\Application\chrome.exe"],
    ),
    (
        "quark",
        "夸克浏览器",
        "quark.exe",
        [
            r"%ProgramFiles%\Quark\quark.exe",
            r"%ProgramFiles(x86)%\Quark\quark.exe",
            r"%LOCALAPPDATA%\Quark\Application\quark.exe",
        ],
    ),
]


def _from_registry(exe: str) -> str | None:
    """从 App Paths 读取安装路径，覆盖非常规安装位置。"""
    if winreg is None:
        return None
    locations = [
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"),
        (winreg.HKEY_CURRENT_USER, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"),
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\{exe}"),
    ]
    for root, sub in locations:
        try:
            with winreg.OpenKey(root, sub) as key:
                value = winreg.QueryValue(key, None)
        except OSError:
            continue
        if value:
            candidate = Path(value.strip('"'))
            if candidate.exists():
                return str(candidate)
    return None


def _scan_drives(folder: str, exe: str) -> list[str]:
    """在各盘符根目录下找 <folder>\\<exe> 或 <folder>\\<版本号>\\<exe>（夸克常见装法）。"""
    found: list[str] = []
    for letter in string.ascii_uppercase:
        root = Path(f"{letter}:\\")
        if not root.exists():
            continue
        direct = root / folder / exe
        if direct.exists():
            found.append(str(direct))
            continue
        base = root / folder
        if base.is_dir():
            versions = sorted(child for child in base.iterdir() if (child / exe).exists())
            if versions:
                found.append(str(versions[-1] / exe))
    return found


def discover_browsers() -> list[BrowserInfo]:
    found: list[BrowserInfo] = []
    seen: set[str] = set()
    for key, name, exe, paths in sorted(_CANDIDATES,key=lambda p: {"chrome":0,"edge":1,"brave":2,"vivaldi":3}.get(p[0],4)):
        candidates = [_from_registry(exe)]
        if key == "quark":
            candidates += _scan_drives("Quark", "quark.exe")
        candidates += [os.path.expandvars(p) for p in paths]
        for candidate in candidates:
            if not candidate:
                continue
            path = Path(candidate)
            if not path.exists():
                continue
            identity = str(path.resolve()).lower()
            if identity in seen:
                continue
            seen.add(identity)
            found.append(BrowserInfo(key=key, name=name, path=str(path)))
            break
    return found


def find_browser(key: str) -> BrowserInfo | None:
    for info in discover_browsers():
        if info.key == key:
            return info
    return None

def default_browser_key() -> str:
    """只读当前 HTTPS 关联，首次选择保持用户日常浏览器。"""
    if winreg is None:return ''
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r'Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice') as key:
            value=str(winreg.QueryValueEx(key,'ProgId')[0]).lower()
        for prefix,name in [('quark','quark'),('qqbrowser','qqbrowser'),('msedge','edge'),('brave','brave'),('vivaldi','vivaldi'),('360chrome','360'),('360se','360se'),('sogou','sogou'),('chrome','chrome')]:
            if prefix in value:return name
    except OSError:pass
    return ''
