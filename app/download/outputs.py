"""下载产物提交：保留已有文件，临时文件与任务隔离。"""
from __future__ import annotations

import threading
import uuid
from pathlib import Path

_lock = threading.Lock()


def temporary_output(dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    return dest.with_name(f".{dest.stem}.{uuid.uuid4().hex}.part{dest.suffix}")


def commit_output(temp: Path, dest: Path) -> Path:
    """以独占创建预留文件名；同名自动编号，不替换旧素材。"""
    with _lock:
        index = 0
        while True:
            target = dest if not index else dest.with_name(f"{dest.stem} ({index}){dest.suffix}")
            try:
                with target.open("xb"):
                    pass
                break
            except FileExistsError:
                index += 1
        try:
            temp.replace(target)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return target
