"""极简 CDP 客户端：同步 WebSocket + 后台读线程。"""

from __future__ import annotations

import json
import logging
import threading
import inspect
from typing import Callable

from websockets.sync.client import connect

logger = logging.getLogger(__name__)


class CDPError(RuntimeError):
    """CDP 调用失败。"""


class CDPClient:
    def __init__(self) -> None:
        self._ws = None
        self._reader: threading.Thread | None = None
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._id_lock = threading.Lock()
        self._pending: dict[int, tuple[threading.Event, list]] = {}
        self._listeners: list[Callable[[dict], None]] = []
        self._close_listeners: list[Callable[[], None]] = []
        self._next_id = 0
        self._closed = True

    # ---------- 生命周期 ----------
    def connect(self, ws_url: str, timeout: float = 20.0) -> None:
        options={"proxy":None} if "proxy" in inspect.signature(connect).parameters else {}
        self._ws = connect(ws_url, max_size=None, open_timeout=timeout, **options)
        self._closed = False
        self._reader = threading.Thread(target=self._read_loop, name="cdp-reader", daemon=True)
        self._reader.start()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._ws.close()
        except Exception:
            pass
        with self._lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for event, box in pending:
            event.set()

    @property
    def alive(self) -> bool:
        return not self._closed and self._ws is not None

    # ---------- 事件订阅 ----------
    def on_event(self, callback: Callable[[dict], None]) -> None:
        self._listeners.append(callback)
        def unsubscribe():
            if callback in self._listeners:
                self._listeners.remove(callback)
        return unsubscribe

    def on_close(self, callback: Callable[[], None]) -> None:
        self._close_listeners.append(callback)

    # ---------- 请求 ----------
    def send(
        self,
        method: str,
        params: dict | None = None,
        session_id: str | None = None,
        timeout: float = 30.0,
    ) -> dict:
        if self._ws is None or self._closed:
            raise CDPError("浏览器未连接")
        with self._id_lock:
            self._next_id += 1
            msg_id = self._next_id

        payload: dict = {"id": msg_id, "method": method, "params": params or {}}
        if session_id:
            payload["sessionId"] = session_id

        event = threading.Event()
        box: list = []
        with self._lock:
            self._pending[msg_id] = (event, box)
        try:
            with self._send_lock:
                self._ws.send(json.dumps(payload))
        except Exception as exc:
            with self._lock:
                self._pending.pop(msg_id, None)
            raise CDPError(f"{method} 发送失败: {exc}") from exc

        if not event.wait(timeout):
            with self._lock:
                self._pending.pop(msg_id, None)
            raise CDPError(f"{method} 调用超时")
        if not box:
            raise CDPError(f"{method} 失败：浏览器连接已关闭")
        message = box[0]
        if "error" in message:
            raise CDPError(f"{method} 失败: {message['error'].get('message')}")
        return message.get("result", {})

    # ---------- 内部 ----------
    def _read_loop(self) -> None:
        try:
            while not self._closed:
                raw = self._ws.recv()
                message = json.loads(raw)
                if "id" in message:
                    with self._lock:
                        entry = self._pending.pop(message["id"], None)
                    if entry:
                        entry[1].append(message)
                        entry[0].set()
                    continue
                for listener in list(self._listeners):
                    try:
                        listener(message)
                    except Exception:
                        logger.exception("CDP 事件处理失败")
        except Exception:
            logger.debug("CDP 读线程结束", exc_info=True)
        finally:
            self._closed = True
            with self._lock:
                pending = list(self._pending.values())
                self._pending.clear()
            for event, _box in pending:
                event.set()
            for callback in list(self._close_listeners):
                try:
                    callback()
                except Exception:
                    logger.exception("关闭回调失败")
