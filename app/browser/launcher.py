"""启动浏览器并等待调试端口就绪。"""

from __future__ import annotations

import socket
import subprocess
import time
import json
import re
import threading
from pathlib import Path
from urllib.parse import urlparse

import httpx

# 保持后台标签页的计时器、渲染与画面输出不被节流，录制期间即使窗口被遮挡也能继续出帧
_LAUNCH_FLAGS = [
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-features=Translate,CalculateNativeWinOcclusion",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    "--disable-popup-blocking",
    "--remote-debugging-address=127.0.0.1",
    "--restore-last-session",
]

_START_LOCK = threading.Lock()

def open_daily(browser_path: str):
    """不指定独立配置、不启动调试，行为与直接打开浏览器一致。"""
    return subprocess.Popen([browser_path],close_fds=True)


def endpoint(port: int, timeout: float = 0.8) -> str:
    """本机连接绕过系统代理，且不信任端口返回的远端 WebSocket。"""
    if not 0 < int(port) < 65536:
        raise ValueError("调试端口必须在 1–65535 之间")
    with httpx.Client(timeout=timeout, trust_env=False) as client:
        response=client.get(f"http://127.0.0.1:{port}/json/version")
        response.raise_for_status()
        url=response.json().get("webSocketDebuggerUrl", "")
    parsed=urlparse(url)
    if parsed.scheme!="ws" or parsed.hostname not in ("localhost","127.0.0.1","::1") or parsed.port!=int(port):
        raise ValueError("调试接口没有返回有效的本机浏览器 WebSocket 地址")
    return url


def _profile_ports(profile: Path) -> list[int]:
    ports=[]
    for name in (".rg-debug-port","DevToolsActivePort"):
        try:ports.append(int((profile/name).read_text("utf-8").splitlines()[0]))
        except (OSError,ValueError,IndexError):pass
    return ports

def _remember_endpoint(browser_path: str,profile:Path,ws_url:str):
    value={'browser_path':str(Path(browser_path).resolve()),'profile':str(profile.resolve()),'ws_url':ws_url}
    temp=profile/'.rg-debug-endpoint.tmp'
    temp.write_text(json.dumps(value),encoding='utf-8');temp.replace(profile/'.rg-debug-endpoint.json')

def _remembered_endpoint(profile:Path,browser_path=None):
    try:
        record=json.loads((profile/'.rg-debug-endpoint.json').read_text('utf-8'))
        if record.get('profile','').lower()!=str(profile.resolve()).lower():return None
        if browser_path and record.get('browser_path','').lower()!=str(Path(browser_path).resolve()).lower():return None
        old=record['ws_url'];port=urlparse(old).port
        current=endpoint(port)
        # 浏览器级 GUID 必须相同：旧端口被另一个实例占用时不能误接。
        if current==old:return {'port':port,'name':Path(record['browser_path']).stem,'ws_url':current}
    except (OSError,ValueError,KeyError,TypeError,httpx.HTTPError):pass
    return None


def discover_running(browser_path: str | None = None, profiles=()) -> list[dict]:
    """只检查已知配置/运行浏览器声明的端口，不扫描网络或日常浏览器数据。"""
    remembered=[value for folder in profiles if (value:=_remembered_endpoint(Path(folder),browser_path))]
    candidates=[(value['port'],value['name']) for value in remembered]
    script=r'''$names=@('chrome.exe','msedge.exe','brave.exe','vivaldi.exe','360chrome.exe','360se.exe','QQBrowser.exe','quark.exe','sogouexplorer.exe','browser.exe'); Get-CimInstance Win32_Process | Where-Object { $names -contains $_.Name } | Select-Object ExecutablePath,CommandLine | ConvertTo-Json -Compress'''
    try:
        script="[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new();"+script
        result=subprocess.run(["powershell","-NoProfile","-NonInteractive","-Command",script],capture_output=True,timeout=6,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        processes=json.loads(result.stdout.decode("utf-8-sig",errors="replace") or "[]")
        if isinstance(processes,dict):processes=[processes]
        for process in processes:
            exe=process.get("ExecutablePath") or ""
            if browser_path and exe.lower()!=str(Path(browser_path)).lower():continue
            command=process.get("CommandLine") or ""
            if browser_path and profiles:
                selected_profile=re.search(r'--user-data-dir(?:=|\s+)(?:"([^"]+)"|([^\s"]+))',command)
                if not selected_profile:continue
                identity=str(Path(selected_profile[1] or selected_profile[2]).resolve()).lower()
                if identity not in {str(Path(folder).resolve()).lower() for folder in profiles}:continue
            match=re.search(r'--remote-debugging-port(?:=|\s+)(\d+)',command)
            if not match:continue
            port=int(match[1])
            if port:candidates.append((port,Path(exe).stem or "已打开浏览器"))
            else:
                profile=re.search(r'--user-data-dir(?:=|\s+)(?:"([^"]+)"|([^\s"]+))',command)
                if profile:candidates.extend((p,Path(exe).stem) for p in _profile_ports(Path(profile[1] or profile[2])))
    except (OSError,ValueError,subprocess.TimeoutExpired):pass
    found=[];seen=set()
    for port,name in candidates:
        if port in seen:continue
        seen.add(port)
        try:found.append({"port":port,"name":name,"ws_url":endpoint(port)})
        except Exception:pass
    return found


def connect_or_launch(browser_path: str, user_data_dir: Path, timeout: float = 30.0) -> str:
    """先复用旧端口，避免同一配置的第二次启动忽略新端口参数。"""
    with _START_LOCK:
        remembered=_remembered_endpoint(user_data_dir,browser_path)
        if remembered:return remembered['ws_url']
        existing=discover_running(browser_path,[user_data_dir])
        if existing:
            _remember_endpoint(browser_path,user_data_dir,existing[0]['ws_url'])
            return existing[0]["ws_url"]
        port=free_port()
        # 先记录请求端口，即便窗口启动慢，下一次也能重新发现而不再换端口。
        user_data_dir.mkdir(parents=True,exist_ok=True)
        (user_data_dir/".rg-debug-port").write_text(str(port),"utf-8")
        proc=launch(browser_path,port,user_data_dir)
        try:
            ws=wait_endpoint(port,timeout);_remember_endpoint(browser_path,user_data_dir,ws);return ws
        except RuntimeError as exc:
            existing=discover_running(browser_path,[user_data_dir])
            if existing:
                _remember_endpoint(browser_path,user_data_dir,existing[0]['ws_url']);return existing[0]['ws_url']
            raise RuntimeError(f"BROWSER_DEBUG_UNAVAILABLE：浏览器窗口已启动，但端口 {port} 未就绪。进程状态：{proc.poll()}。\n"
                               "可点击‘连接已打开’重新发现。若该工作区窗口原先未启用调试，请先自行关闭该工作区浏览器，再启动连接；无需关闭日常浏览器。\n"
                               "Chrome / Edge 使用独立工作区；国产浏览器需 Chromium 极速内核。企业策略禁止调试或浏览器不支持参数时，请换用 Chrome / Edge。\n"
                               f"工作区：{user_data_dir}\n{exc}") from exc


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def launch(browser_path: str, port: int, user_data_dir: Path) -> subprocess.Popen:
    args = [
        browser_path,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={user_data_dir}",
        *_LAUNCH_FLAGS,
    ]
    return subprocess.Popen(args, close_fds=True)


def wait_endpoint(port: int, timeout: float = 40.0) -> str:
    """轮询 /json/version，返回浏览器级 WebSocket 调试地址。"""
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:return endpoint(port,timeout=min(1.0,max(.1,deadline-time.monotonic())))
        except Exception as exc:last_error=exc
        time.sleep(0.25)
    raise RuntimeError(f"浏览器调试端口未就绪: {last_error}")
