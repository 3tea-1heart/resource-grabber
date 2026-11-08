"""持久化操作历史：不保存网页正文、输入值和凭据。"""
from __future__ import annotations
import json
import sqlite3
import threading
import time
import weakref
from contextlib import contextmanager
from .security import scrub

class AuditStore:
    def __init__(self,path):
        path.parent.mkdir(parents=True,exist_ok=True)
        self.path=path;self.lock=threading.RLock();self.observed=weakref.WeakSet()
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, time REAL, actor TEXT, action TEXT, status TEXT, request_id TEXT, details TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS api_jobs(id TEXT PRIMARY KEY, data TEXT)")

    @contextmanager
    def connect(self):
        db=sqlite3.connect(self.path,timeout=10)
        try:
            with db:yield db
        finally:
            db.close()

    def record(self,actor,action,status="ok",details=None,request_id=""):
        with self.lock,self.connect() as db:
            db.execute("INSERT INTO events(time,actor,action,status,request_id,details) VALUES(?,?,?,?,?,?)",
                       (time.time(),actor,action,status,request_id,json.dumps(scrub(details or {}),ensure_ascii=False)))

    def events(self,after=0,limit=100,query=""):
        with self.lock,self.connect() as db:
            rows=db.execute("SELECT * FROM events WHERE id>? AND (action LIKE ? OR actor LIKE ? OR details LIKE ?) ORDER BY id LIMIT ?",
                            (after,*(["%"+query+"%"]*3),min(200,max(1,limit)))).fetchall()
        return [dict(id=r[0],time=r[1],actor=r[2],action=r[3],status=r[4],request_id=r[5],details=json.loads(r[6])) for r in rows]

    def recent(self,limit=100,query=""):
        with self.lock,self.connect() as db:
            rows=db.execute("SELECT * FROM events WHERE action LIKE ? OR actor LIKE ? OR details LIKE ? ORDER BY id DESC LIMIT ?",
                            (*(["%"+query+"%"]*3),min(200,max(1,limit)))).fetchall()
        return [dict(id=r[0],time=r[1],actor=r[2],action=r[3],status=r[4],request_id=r[5],details=json.loads(r[6])) for r in rows]

    def save_job(self,job):
        with self.lock,self.connect() as db:
            db.execute("INSERT OR REPLACE INTO api_jobs VALUES(?,?)",(job["id"],json.dumps(scrub(job),ensure_ascii=False)))

    def jobs(self):
        with self.lock,self.connect() as db:
            rows=db.execute("SELECT data FROM api_jobs ORDER BY rowid DESC LIMIT 200").fetchall()
        return [json.loads(row[0]) for row in rows]

    def observe(self,session):
        if session.client in self.observed:
            return
        self.observed.add(session.client)
        budget={'start':time.monotonic(),'count':0}
        def receive(event):
            now=time.monotonic()
            if now-budget['start']>60:budget.update(start=now,count=0)
            if event.get('method')=='Runtime.bindingCalled':
                budget['count']+=1
                if budget['count']>100:return
            if event.get("method")=="Target.targetInfoChanged":
                target=event.get("params",{}).get("targetInfo",{})
                if target.get("type")=="page":
                    self.record("browser","page.navigation",details={"url":target.get("url"),"title":target.get("title")})
            elif event.get("method")=="Runtime.bindingCalled" and event.get("params",{}).get("name")=="__rgAudit":
                try:
                    data=json.loads(event["params"]["payload"][:4000])
                    self.record("browser","page.interaction",details={k:data.get(k) for k in ("type","tag","url")})
                except (ValueError,TypeError):
                    pass
        session.on_event(receive)
