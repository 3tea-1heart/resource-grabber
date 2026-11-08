"""日常浏览器扩展桥：回环 WebSocket、一次配对、复用现有 CDP 会话接口。"""
from __future__ import annotations
import json
import re
import secrets
import threading
import time
from pathlib import Path
from websockets.sync.server import serve
from .cdp import CDPError
from .session import BrowserSession
from ..automation.security import protect_json,unprotect_json


class BridgeClient:
    def __init__(self,ws):
        self.ws=ws;self.alive=True;self._next=0;self._pending={};self.error=''
        self._lock=threading.RLock();self._write=threading.Lock();self._listeners=[];self._closers=[]

    def on_event(self,fn):
        self._listeners.append(fn)
        def unsubscribe():
            if fn in self._listeners:self._listeners.remove(fn)
        return unsubscribe

    def on_close(self,fn):self._closers.append(fn)

    def send(self,method,params=None,session_id=None,timeout=15):
        with self._lock:
            if not self.alive:raise CDPError('BROWSER_BRIDGE_DISCONNECTED：日常浏览器扩展已断开。'+self.error)
            self._next+=1;key=self._next;event=threading.Event();box=[];self._pending[key]=(event,box)
        try:
            try:
                with self._write:self.ws.send(json.dumps({'id':key,'method':method,'params':params or {},'sessionId':session_id}))
            except Exception as exc:
                raise CDPError('BROWSER_BRIDGE_DISCONNECTED：发送请求失败（'+type(exc).__name__+'）') from exc
            if not event.wait(timeout):raise CDPError(f'{method} 扩展调用超时；请检查浏览器权限或调试提示')
            if not box:raise CDPError('BROWSER_BRIDGE_DISCONNECTED：扩展连接已关闭')
            response=box[0]
            if response.get('error'):raise CDPError(f"{method}：{response['error'].get('message','扩展操作失败')}")
            return response.get('result',{})
        finally:
            with self._lock:self._pending.pop(key,None)

    def feed(self,message):
        if 'id' in message:
            with self._lock:pending=self._pending.get(message['id'])
            if pending:pending[1].append(message);pending[0].set()
        else:
            for fn in list(self._listeners):
                try:fn(message)
                except Exception:pass

    def close(self):
        self._finish()
        try:self.ws.close()
        except Exception:pass

    def _finish(self):
        with self._lock:
            if not self.alive:return
            self.alive=False
            for event,_ in self._pending.values():event.set()
        for fn in list(self._closers):
            try:fn()
            except Exception:pass


class BridgeServer:
    def __init__(self,data_dir:Path,on_connect):
        self.folder=Path(data_dir)/'bridge';self.folder.mkdir(parents=True,exist_ok=True)
        self.on_connect=on_connect;self.server=None;self.port=0;self.sessions=[];self._lock=threading.Lock()
        self.code=secrets.token_hex(4).upper();self.code_until=time.monotonic()+600
        self._failures=[];self._connecting=set()
        self.credentials=self.folder/'credential.bin'
        try:self.token=unprotect_json(self.credentials)['token']
        except FileNotFoundError:
            self.token=secrets.token_urlsafe(32);protect_json(self.credentials,{'token':self.token})

    def start(self):
        for port in range(18765,18776):
            try:
                self.server=serve(self._handle,'127.0.0.1',port,max_size=16*1024*1024,open_timeout=3,close_timeout=2,ping_interval=15,ping_timeout=15)
                self.port=port;break
            except OSError:continue
        if not self.server:raise RuntimeError('BRIDGE_PORT_BUSY：18765–18775 本机桥接端口均被占用')
        threading.Thread(target=self.server.serve_forever,daemon=True,name='browser-bridge').start()

    def renew_code(self):
        with self._lock:self.code=secrets.token_hex(4).upper();self.code_until=time.monotonic()+600
        return self.code

    def _handle(self,ws):
        client=None;identity=None;registered=False
        try:
            origin=ws.request.headers.get('Origin','')
            if not re.fullmatch(r'chrome-extension://[a-p]{32}',origin):
                ws.close(1008,'仅允许已安装浏览器扩展');return
            request=json.loads(ws.recv(timeout=4))
            if not isinstance(request,dict):return
            now=time.monotonic()
            with self._lock:
                self._failures=[x for x in self._failures if now-x<60]
                authorized=isinstance(request.get('token'),str) and secrets.compare_digest(request['token'],self.token)
                paired=False
                if not authorized and len(self._failures)<10 and now<self.code_until and isinstance(request.get('code'),str):
                    authorized=secrets.compare_digest(request['code'].strip().upper(),self.code)
                    paired=authorized
                if not authorized:self._failures.append(now)
                identity=origin
                if authorized and identity in self._connecting:
                    ws.send(json.dumps({'type':'error','message':'该扩展已有连接'}));return
                if authorized:
                    self._connecting.add(identity);registered=True
                    if paired:self.code_until=0
            if not authorized:
                ws.send(json.dumps({'type':'error','message':'配对码无效或已过期，请在软件中重新获取'}));return
            ws.send(json.dumps({'type':'paired' if paired else 'authenticated',**({'token':self.token} if paired else {})}))
            client=BridgeClient(ws)
            session=BrowserSession.from_client(client,kind='extension')
            session.bridge_name=str(request.get('name') or '日常浏览器')[:80]
            with self._lock:self.sessions=[s for s in self.sessions if s.alive]+[session]
            # 先接收响应，再异步交给 GUI；回调不能阻塞 WebSocket 收包线程。
            threading.Thread(target=lambda:self.on_connect(session),daemon=True).start()
            for raw in ws:
                message=json.loads(raw)
                if isinstance(message,dict):client.feed(message)
        except Exception as exc:
            if client:client.error='BRIDGE_TRANSPORT_FAILED：'+type(exc).__name__
        finally:
            if client:client._finish()
            if registered:
                with self._lock:self._connecting.discard(identity)

    def available(self):
        with self._lock:return [s for s in self.sessions if s.alive]

    def close(self):
        if self.server:self.server.shutdown()
        for s in self.available():s.close()
