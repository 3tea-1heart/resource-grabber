"""网页正文导出为 Markdown。"""

from __future__ import annotations

import datetime
import re
from pathlib import Path

import trafilatura

from ..utils import safe_filename
from ..download.outputs import temporary_output, commit_output

_TAG_RE = re.compile(r"<[^>]+>")


def _fallback_text(html: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    text = _TAG_RE.sub("\n", text)
    lines = [line.strip() for line in text.splitlines()]
    return "\n\n".join(line for line in lines if line)


def save_markdown(page: dict, outdir: Path) -> Path:
    """page 来自页面脚本 __RG_PAGE__：title / url / html。"""
    title = page.get("title") or "未命名页面"
    url = page.get("url") or ""
    html = page.get("html") or ""

    body = ""
    try:
        body = trafilatura.extract(
            html,
            output_format="markdown",
            include_images=True,
            include_links=True,
            include_formatting=True,
            favor_precision=False,
        ) or ""
    except Exception:
        body = ""
    if not body.strip():
        body = _fallback_text(html)

    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    front_matter = f"---\ntitle: {title}\nsource: {url}\nsaved: {stamp}\n---\n\n"
    content = f"{front_matter}# {title}\n\n{body.strip()}\n\n> 来源：{url}\n"

    outdir.mkdir(parents=True, exist_ok=True)
    dest = outdir / f"{safe_filename(title)}.md"
    temp = temporary_output(dest)
    temp.write_text(content, "utf-8")
    return commit_output(temp, dest)
