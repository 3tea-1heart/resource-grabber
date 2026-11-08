"""Windows 当前用户 DPAPI 保护与统一脱敏。"""
from __future__ import annotations
import ctypes
from ctypes import wintypes
import json
import logging
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

SECRET = re.compile(r"cookie|authorization|password|passwd|secret|token|session|csrf|xsrf|signature|ticket|^code$|^key$|^sign$",re.I)
_protect_lock=threading.RLock()

def safe_url(value):
    try:
        p=urlsplit(value)
        if p.scheme not in ("http","https"):
            return value
        host=p.hostname or ""
        if p.port:
            host+=f":{p.port}"
        query=urlencode([(k,"[REDACTED]" if SECRET.search(k) else v) for k,v in parse_qsl(p.query,keep_blank_values=True)])
        return urlunsplit((p.scheme,host,p.path,query,""))
    except ValueError:
        return "[INVALID_URL]"

def scrub(value):
    if isinstance(value,dict):
        return {str(k):"[REDACTED]" if SECRET.search(str(k)) and str(k) not in {"code"} else scrub(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):
        return [scrub(v) for v in value]
    if not isinstance(value,str):
        return value
    value=re.sub(r"https?://[^\s<>\"')]+",lambda m:safe_url(m[0]),value)
    value=re.sub(r"(?im)\b(cookie|set-cookie|authorization)\s*:\s*[^\r\n]+",r"\1: [REDACTED]",value)
    value=re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*","Bearer [REDACTED]",value)
    value=re.sub(r"(?i)\b(password|token|secret|sessionid|csrf|xsrf)\s*[=:]\s*[^\s&<\"']+",r"\1=[REDACTED]",value)
    return value

class RedactingFilter(logging.Filter):
    def filter(self,record):
        record.msg=scrub(record.getMessage());record.args=()
        if record.exc_info:
            record.exc_text=scrub(logging.Formatter().formatException(record.exc_info))
            record.exc_info=None
        return True

class Blob(ctypes.Structure):
    _fields_=[("cbData",wintypes.DWORD),("pbData",ctypes.POINTER(ctypes.c_ubyte))]

def _crypt(data: bytes, decrypt=False) -> bytes:
    if not hasattr(ctypes,"windll"):
        raise RuntimeError("凭据保护需要 Windows DPAPI；不会回退为明文保存")
    buf=ctypes.create_string_buffer(data)
    source=Blob(len(data),ctypes.cast(buf,ctypes.POINTER(ctypes.c_ubyte)));out=Blob()
    crypt=ctypes.windll.crypt32
    if decrypt:
        ok=crypt.CryptUnprotectData(ctypes.byref(source),None,None,None,None,1,ctypes.byref(out))
    else:
        ok=crypt.CryptProtectData(ctypes.byref(source),"ResourceGrabber",None,None,None,1,ctypes.byref(out))
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out.pbData,out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)

def protect_json(path: Path,value):
    with _protect_lock:
        path.parent.mkdir(parents=True,exist_ok=True)
        temp=path.with_suffix(path.suffix+".tmp")
        try:
            temp.write_bytes(_crypt(json.dumps(value,ensure_ascii=False).encode("utf-8")))
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)

def unprotect_json(path: Path):
    return json.loads(_crypt(path.read_bytes(),True).decode("utf-8"))

class CookieVault:
    def __init__(self,path: Path):
        self.path=path

    def save(self,session):
        cookies=session.cookies()
        protect_json(self.path,{"cookies":cookies})
        return len(cookies)

    def restore(self,session):
        if not self.path.exists():
            return 0
        old={(c.get("domain"),c.get("path"),c.get("name")) for c in session.cookies()}
        fields={"name","value","domain","path","secure","httpOnly","sameSite","expires"}
        cookies=[]
        for c in unprotect_json(self.path).get("cookies",[]):
            if (c.get("domain"),c.get("path"),c.get("name")) in old:
                continue
            item={k:v for k,v in c.items() if k in fields}
            if item.get("expires",0)<=0:
                item.pop("expires",None)
            cookies.append(item)
        if cookies:
            session.client.send("Storage.setCookies",{"cookies":cookies})
        return len(cookies)
