"""浏览器会话：标签页管理、脚本执行、Cookie 读取。"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from urllib.parse import urlparse

from .cdp import CDPClient, CDPError

logger = logging.getLogger(__name__)

# 夸克等国产浏览器会创建大量内部页面，这些页面无法捕捉，直接隐藏
_SKIP_PAGE_PREFIXES = ("chrome://", "edge://", "uccd://", "quark://", "chrome-extension://", "devtools://", "about:")


@dataclass
class PageInfo:
    target_id: str
    title: str
    url: str


class BrowserSession:
    def __init__(self, ws_url: str) -> None:
        self.client = CDPClient()
        self.client.connect(ws_url)
        self.client.send("Target.setDiscoverTargets", {"discover": True})
        self._last_session: str | None = None
        self.kind='cdp'
        self.target_counts={}

    @classmethod
    def from_client(cls,client,kind='extension'):
        obj=cls.__new__(cls);obj.client=client;obj._last_session=None;obj.kind=kind;obj.target_counts={}
        return obj

    @property
    def alive(self) -> bool:
        return self.client.alive

    def close(self) -> None:
        self.client.close()

    def on_event(self, callback) -> None:
        return self.client.on_event(callback)

    def on_close(self, callback) -> None:
        self.client.on_close(callback)

    def pages(self, timeout: float = 8.0) -> list[PageInfo]:
        result = self.client.send("Target.getTargets", timeout=timeout)
        targets=[x for x in result.get('targetInfos',[]) if x.get('type')=='page']
        self.target_counts={'all':len(targets),'internal':sum(x.get('url','').lower().startswith(_SKIP_PAGE_PREFIXES) for x in targets)}
        pages: list[PageInfo] = []
        for info in result.get("targetInfos", []):
            if info.get("type") != "page":
                continue
            url = info.get("url", "")
            if not url or url.lower().startswith(_SKIP_PAGE_PREFIXES):
                continue
            pages.append(
                PageInfo(target_id=info["targetId"], title=info.get("title", ""), url=url)
            )
        return pages

    def attach(self, target_id: str) -> str:
        """附加到标签页，返回可用于后续命令的 sessionId。"""
        result = self.client.send("Target.attachToTarget", {"targetId": target_id, "flatten": True})
        session_id = str(result["sessionId"])
        self._last_session = session_id
        return session_id

    def detach(self, session_id: str) -> None:
        try:
            self.client.send("Target.detachFromTarget", {"sessionId": session_id})
        except CDPError:
            pass
        if session_id == self._last_session:
            self._last_session = None

    def evaluate(self, session_id: str, expression: str, await_promise: bool = False, timeout: float = 20.0):
        result = self.client.send(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": await_promise},
            session_id=session_id,
            timeout=timeout,
        )
        if result.get("exceptionDetails"):
            detail = result["exceptionDetails"].get("text", "脚本执行失败")
            raise RuntimeError(detail)
        return result.get("result", {}).get("value")

    def cookies(self, urls: list[str] | None = None) -> list[dict]:
        """读取 Cookie：Chrome 走全量接口，夸克需要附加标签页或 Storage 域兜底。"""
        if urls:
            try:
                cookies = self.client.send("Network.getCookies", {"urls": urls}).get("cookies", [])
                if cookies:
                    return cookies
            except CDPError:
                logger.debug("按 URL 读取 Cookie 失败，改用全量读取")

        try:
            return self.client.send("Network.getAllCookies", {}).get("cookies", [])
        except CDPError:
            pass

        # 夸克等浏览器要求在全量接口上带 sessionId
        temp_session = None
        session_id = self._last_session
        if session_id is None:
            pages = self.pages()
            if pages:
                temp_session = self.attach(pages[0].target_id)
                session_id = temp_session
        if session_id:
            try:
                self.client.send("Network.enable", {}, session_id=session_id)
                return self.client.send(
                    "Network.getAllCookies", {}, session_id=session_id
                ).get("cookies", [])
            except CDPError:
                logger.debug("带 sessionId 读取 Cookie 失败，改用 Storage.getCookies", exc_info=True)
            finally:
                if temp_session:
                    self.detach(temp_session)

        try:
            return self.client.send("Storage.getCookies", {}).get("cookies", [])
        except CDPError:
            logger.debug("Storage.getCookies 也不可用")
            return []

    @staticmethod
    def _domain_matches(cookie: dict, host: str) -> bool:
        domain = (cookie.get("domain") or "").lstrip(".").lower()
        if not domain or not host:
            return False
        return host == domain or host.endswith("." + domain)

    def cookie_header(self, url: str) -> str:
        """把 Cookie 拼成请求头，用于直接抓取媒体文件。"""
        host = (urlparse(url).hostname or "").lower()
        try:
            cookies = self.cookies([url])
        except CDPError:
            return ""
        parsed = urlparse(url)
        path = parsed.path or "/"
        def matches(cookie):
            domain = cookie.get("domain", "")
            cp = cookie.get("path") or "/"
            domain_ok = self._domain_matches(cookie, host) if domain.startswith(".") else host == domain.lower()
            path_ok = path == cp or (path.startswith(cp) and (cp.endswith("/") or path[len(cp):].startswith("/")))
            expires = cookie.get("expires", -1)
            return bool(cookie.get("name") and domain_ok and path_ok
                        and (not cookie.get("secure") or parsed.scheme == "https")
                        and (expires <= 0 or expires > time.time()))
        picked = sorted((c for c in cookies if matches(c)), key=lambda c: -len(c.get("path") or "/"))
        return "; ".join(f"{c['name']}={c['value']}" for c in picked)

    def snapshot_hook(self, session_id: str) -> list[dict]:
        raw = self.evaluate(session_id, "window.__RG_SNAPSHOT__ ? window.__RG_SNAPSHOT__() : '[]'")
        if not raw:
            return []
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return []
