"""把 CDP 读到的 Cookie 转成 yt-dlp / ffmpeg 能用的文件。"""

from __future__ import annotations

from pathlib import Path


# 会话级 Cookie 没有过期时间，写一个远期时间戳，避免被当成已失效
_FUTURE = 2145916800


def write_netscape(cookies: list[dict], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Netscape HTTP Cookie File", "# 由素材捕捉器自动生成", ""]
    for cookie in cookies:
        domain = cookie.get("domain") or ""
        name = cookie.get("name") or ""
        if not domain or not name:
            continue
        expires = int(cookie.get("expires") or 0)
        if expires <= 0:
            expires = _FUTURE
        row = [
            domain,
            "TRUE" if domain.startswith(".") else "FALSE",
            cookie.get("path") or "/",
            "TRUE" if cookie.get("secure") else "FALSE",
            str(expires),
            name,
            str(cookie.get("value", "")).replace("\n", ""),
        ]
        lines.append("\t".join(row))
    path.write_text("\n".join(lines) + "\n", "utf-8")
    return path
