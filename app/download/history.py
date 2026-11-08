"""任务历史只保存可序列化的摘要，不恢复旧线程或浏览器会话。"""
from __future__ import annotations
import json
import math
from pathlib import Path
from .tasks import Task

def load_history(path: Path) -> list[Task]:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    tasks = []
    if not isinstance(rows, list):
        return tasks
    for row in rows[-1000:]:
        if not isinstance(row, dict):
            continue
        try:
            task = Task(**{key: row[key] for key in
                          ("id", "title", "kind", "status", "progress", "message", "output", "source", "page_url") if key in row})
            if type(task.id) is not int or task.id < 1:
                continue
            if any(not isinstance(getattr(task,k),str) for k in ("title","kind","status","message","output","source","page_url")):
                continue
            if not isinstance(task.progress,(int,float)) or not math.isfinite(task.progress):
                continue
            task.progress = max(0.0,min(1.0,task.progress))
            if task.status not in {"queued","running","failed","done","cancelled"}:
                continue
            if task.status in ("queued", "running"):
                task.status = "failed"
                task.message = "上次退出时任务未完成，请重新选择网页或资源创建任务。"
            tasks = [old for old in tasks if old.id != task.id]
            tasks.append(task)
        except (TypeError, KeyError, ValueError, OverflowError):
            continue
    return tasks

def save_history(path: Path, tasks) -> None:
    rows = [{key: getattr(task, key) for key in
             ("id", "title", "kind", "status", "progress", "message", "output", "source", "page_url")}
            for task in list(tasks)[-1000:]]
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    temp.replace(path)
