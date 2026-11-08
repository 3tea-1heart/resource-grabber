"""可取消的媒体子进程；独立读取输出避免网络停滞时无法取消。"""
from __future__ import annotations
import queue
import subprocess
import threading
import time
from collections import deque
from .errors import DownloadCancelled

def run_media(command, cancel=None, on_line=None, timeout=1800):
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               text=True, encoding="utf-8", errors="replace",
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    lines = queue.Queue(maxsize=256)
    tail = deque(maxlen=12)
    def read():
        try:
            for line in process.stderr:
                try:
                    lines.put_nowait(line)
                except queue.Full:
                    pass
        finally:
            process.stderr.close()
    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    began = time.monotonic()
    try:
        while process.poll() is None or reader.is_alive() or not lines.empty():
            if cancel is not None and cancel.is_set():
                raise DownloadCancelled()
            if time.monotonic() - began > timeout:
                raise RuntimeError("媒体处理超时，请检查网络或缩短处理范围")
            try:
                line = lines.get(timeout=0.1)
            except queue.Empty:
                continue
            tail.append(line)
            if on_line:
                on_line(line)
        if process.returncode:
            raise RuntimeError("媒体处理失败：" + "".join(tail)[-1200:])
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        reader.join(timeout=2)
