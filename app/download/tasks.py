"""任务队列：线程池执行 + 状态回调。"""

from __future__ import annotations

import dataclasses
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable

from .errors import DownloadCancelled


@dataclass
class Task:
    id: int
    title: str
    kind: str
    status: str = "queued"          # queued / running / done / failed / cancelled
    progress: float = 0.0
    message: str = ""
    output: str = ""
    source: str = ""                # 来源页面/资源地址，用于素材库同源去重
    page_url: str = ""              # 原网页，和 CDN 资源地址分开保存
    work: Callable[[Task], object] | None = None   # 保留执行函数，失败后可重试
    cancel: threading.Event = field(default_factory=threading.Event)


class TaskEngine:
    def __init__(self, workers: int = 3, on_update: Callable[[Task], None] | None = None) -> None:
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="task")
        self._limit = max(1, min(8, workers))
        self._condition = threading.Condition()
        self._active = 0
        self._closed = False
        self._tasks: dict[int, Task] = {}
        self._on_update = on_update
        self._lock = threading.Lock()
        self._next_id = 0

    def set_workers(self, workers: int) -> None:
        with self._condition:
            self._limit = max(1, min(8, workers))
            self._condition.notify_all()

    def submit(
        self,
        title: str,
        kind: str,
        work: Callable[[Task], object],
        source: str = "",
        page_url: str = "",
    ) -> Task:
        with self._lock:
            if self._closed:
                raise RuntimeError("任务队列已关闭")
            self._next_id += 1
            task = Task(id=self._next_id, title=title, kind=kind, source=source, page_url=page_url, work=work)
            self._tasks[task.id] = task
        self._emit(task)
        with self._lock:
            if self._closed:
                task.cancel.set()
                task.status = "cancelled"
            else:
                try:
                    self._pool.submit(self._run, task, work)
                except RuntimeError as exc:
                    task.status = "failed"
                    task.message = str(exc)
        if task.status in ("cancelled","failed"):
            self._emit(task)
        return task

    def notify(self, task: Task) -> None:
        """任务执行过程中主动推送进度。"""
        self._emit(task)

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            for task in self._tasks.values():
                if task.status in ("queued", "running"):
                    task.cancel.set()
        with self._condition:
            self._condition.notify_all()
        self._pool.shutdown(wait=False)

    def idle(self) -> bool:
        with self._lock:
            return all(t.status not in ("queued", "running") for t in self._tasks.values())

    def _run(self, task: Task, work: Callable[[Task], object]) -> None:
        try:
            with self._condition:
                while self._active >= self._limit and not task.cancel.is_set():
                    self._condition.wait(0.1)
                if task.cancel.is_set():
                    raise DownloadCancelled()
                self._active += 1
            try:
                task.status = "running"
                self._emit(task)
                result = work(task)
                task.progress = 1.0
                task.status = "done"
                task.output = str(result or "")
            finally:
                with self._condition:
                    self._active -= 1
                    self._condition.notify_all()
        except DownloadCancelled:
            task.status = "cancelled"
        except Exception as exc:  # 单任务失败不影响队列
            task.status = "failed"
            task.message = str(exc)[:4000]
        self._emit(task)

    def _emit(self, task: Task) -> None:
        if self._on_update is None:
            return
        try:
            self._on_update(dataclasses.replace(task))
        except Exception:
            pass
