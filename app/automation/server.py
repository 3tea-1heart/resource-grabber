"""本机认证 HTTP 接口，后台任务执行固定浏览器操作。"""
from __future__ import annotations
import copy
import json
import secrets
import threading
import time
import uuid
import tempfile
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit,parse_qs
from .security import protect_json,scrub,safe_url,CookieVault
from .scripts import CAPTURE_JS,AUDIT_JS
from ..browser.cdp import CDPError
from ..download.errors import DownloadCancelled,UA

class ApiError(Exception):
    def __init__(self,code,message,stage='request',status=400,retryable=False,suggested_action='',details=None,human=False):
        super().__init__(message)
        self.status=status;self.human=human
        self.data=dict(code=code,message=message,stage=stage,retryable=retryable,suggested_action=suggested_action,details=details or {})

def validate_url(url):
    if not isinstance(url,str) or len(url)>8192:
        raise ApiError('INVALID_URL','网址必须为不超过 8192 字符的字符串')
    try:p=urlsplit(url)
    except ValueError:raise ApiError('INVALID_URL','网址结构无效')
    if p.scheme not in ('http','https') or not p.hostname or p.username or p.password:
        raise ApiError('INVALID_URL','仅允许不含用户名密码的 http/https 地址')
    return url

def access_state(snapshot,status):
    text=snapshot.get('text','');title=snapshot.get('title','');url=snapshot.get('url','').lower()
    short=len(text)<1800 and snapshot.get('article_length',0)<100
    if status==429:
        return ApiError('RATE_LIMITED','站点限制访问频率','access',429,True,'请等待后重试，不要连续请求')
    if short and (any(x in title for x in ('安全验证','环境异常','验证码','访问受限')) or any(x in text for x in ('环境异常','完成验证','人机验证','访问过于频繁','操作过于频繁','请完成安全验证'))):
        return ApiError('HUMAN_VERIFICATION_REQUIRED','网页需要人类完成验证或解除访问限制','access',412,True,'请在浏览器完成验证后重试原任务',human=True)
    login_url=any(x in url for x in ('passport.','/login','/signin')) and any(x in title.lower() for x in ('登录','login','sign in'))
    if (snapshot.get('password_form') and short) or login_url or (short and any(x in text for x in ('请先登录','登录后继续','登录后才能','需要登录才能'))):
        return ApiError('LOGIN_REQUIRED','网页需要登录','access',412,True,'请在浏览器登录后点击前台继续或重试接口',human=True)
    if status in (401,403):
        return ApiError('ACCESS_DENIED',f'网页返回 HTTP {status}，不能确认是否因登录或风控限制','access',403,True,'请人类在浏览器检查权限或验证提示',human=True)
    if status==404 or (short and any(x in text for x in ('该内容已被发布者删除','内容已被删除','页面不存在','视频不见了'))):
        return ApiError('CONTENT_UNAVAILABLE','内容不存在或已删除','access',404,False,'核对地址，删除内容不能由本工具恢复')
    if status and status>=400:
        return ApiError('HTTP_ERROR',f'网页返回 HTTP {status}','access',502,True,'稍后检查站点可用性')
    if short and any(x in text for x in ('请在微信客户端打开','请在微信中打开')):
        return ApiError('APP_REQUIRED','该页面要求在微信客户端中打开','access',412,False,'请人类使用站点指定客户端查看',human=True)
    if not text.strip() and not snapshot.get('images'):
        return ApiError('CONTENT_NOT_READY','页面没有可阅读文字或图片，可能未加载完成或被拦截','extraction',422,True,'请在浏览器检查后重试',human=True)
    return None

class AutomationService:
    def __init__(self,data_dir,output_dir,session_provider,audit,notify=None,on_connect=None,on_event=None,bridge_provider=None):
        self.data_dir=Path(data_dir);self.output_dir=output_dir;self.session_provider=session_provider
        self.audit=audit;self.notify=notify or (lambda event:None);self.on_connect=on_connect or (lambda s,i:None)
        self.on_event=on_event or (lambda event:None);self.profile_key='default';self.owned=None
        self.bridge_provider=bridge_provider or (lambda:[])
        self.lock=threading.RLock();self.browser_lock=threading.Lock();self.pool=ThreadPoolExecutor(4,thread_name_prefix='api')
        self.jobs={j['id']:j for j in audit.jobs()};self.requests={};self.cancels={};self.accepting=True
        for job in self.jobs.values():
            if job['status'] in ('queued','running'):
                job.update(status='failed',error=ApiError('APP_RESTARTED','应用重启，任务未恢复','lifecycle',409,True,'请重新提交原请求').data)
                audit.save_job(job)
        self.server=None

    @property
    def vault(self):
        return CookieVault(self.data_dir/'vault'/f'{self.profile_key}.bin')

    def session(self):
        provided=self.session_provider()
        session=provided if provided and provided.alive else self.owned
        if not session or not session.alive:
            raise ApiError('BROWSER_NOT_CONNECTED','没有已连接的浏览器','browser',409,True,'先在前台连接浏览器，或提交 browser.start')
        self.audit.observe(session)
        return session

    def start(self):
        owner=self
        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup();self.connection.settimeout(10)
            def log_message(self,*args):pass
            def do_GET(self):self.dispatch()
            def do_POST(self):self.dispatch()
            def do_OPTIONS(self):self.reply(403,{'ok':False,'error':ApiError('ORIGIN_NOT_ALLOWED','不允许网页跨域调用').data})
            def reply(self,status,payload):
                data=json.dumps(scrub(payload),ensure_ascii=False).encode('utf-8')
                self.send_response(status);self.send_header('Content-Type','application/json; charset=utf-8')
                self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','no-store')
                self.send_header('X-Content-Type-Options','nosniff');self.end_headers()
                try:self.wfile.write(data)
                except (BrokenPipeError,ConnectionError):pass
            def dispatch(self):
                request_id=uuid.uuid4().hex
                try:
                    if self.headers.get('Host')!=f'127.0.0.1:{owner.server.server_port}' or self.headers.get('Origin'):
                        raise ApiError('ORIGIN_NOT_ALLOWED','只允许本机程序直接调用，不接受网页 Origin',status=403)
                    header=self.headers.get('Authorization','')
                    if not secrets.compare_digest(header,'Bearer '+owner.token):
                        raise ApiError('UNAUTHORIZED','本机认证失败；使用官方客户端读取受保护凭据',status=401)
                    p=urlsplit(self.path);query=parse_qs(p.query)
                    if self.command=='GET':
                        result=owner.get(p.path,query)
                        status=200
                    else:
                        if self.headers.get('Transfer-Encoding') or 'application/json' not in self.headers.get('Content-Type',''):
                            raise ApiError('INVALID_CONTENT_TYPE','请求必须使用 Content-Type: application/json')
                        try:length=int(self.headers.get('Content-Length','0'))
                        except ValueError:raise ApiError('INVALID_BODY','无效 Content-Length')
                        if length<0 or length>65536:raise ApiError('BODY_TOO_LARGE','请求体上限 64 KB',status=413)
                        try:body=json.loads(self.rfile.read(length) or b'{}')
                        except (ValueError,UnicodeError):raise ApiError('INVALID_JSON','请求体不是有效 UTF-8 JSON')
                        if not isinstance(body,dict):raise ApiError('INVALID_BODY','请求体必须是 JSON 对象')
                        result=owner.post(p.path,body);status=202
                    owner.audit.record('api','http.'+self.command,details={'route':p.path},request_id=request_id)
                    self.reply(status,{'ok':True,'request_id':request_id,'data':result})
                except ApiError as exc:
                    owner.audit.record('api','http.'+self.command,'failed',{'route':urlsplit(self.path).path,'error':exc.data},request_id)
                    self.reply(exc.status,{'ok':False,'request_id':request_id,'error':exc.data})
                except Exception as exc:
                    error=owner.error(exc,'request')
                    owner.audit.record('api','http.'+self.command,'failed',{'error':error.data},request_id)
                    self.reply(500,{'ok':False,'request_id':request_id,'error':error.data})
        self.token=secrets.token_urlsafe(48)
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);self.server.daemon_threads=True
        self.server.timeout=.5
        api_dir=self.data_dir/'api';api_dir.mkdir(parents=True,exist_ok=True)
        self.credential_path=api_dir/f'access-{uuid.uuid4().hex}.bin'
        protect_json(self.credential_path,{'token':self.token})
        self.base_url=f'http://127.0.0.1:{self.server.server_port}'
        self.connection_path=api_dir/'connection.json'
        temp=self.connection_path.with_suffix('.tmp')
        temp.write_text(json.dumps({'base_url':self.base_url,'credential_file':str(self.credential_path),'version':1}),encoding='utf-8');temp.replace(self.connection_path)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.audit.record('system','api.started',details={'base_url':self.base_url})
        return self.base_url

    def get(self,path,query):
        if path=='/v1/health':
            error=None;pages=[];transport=None
            try:
                session=self.session();pages=session.pages(timeout=3);connected=True;transport=getattr(session,'kind','cdp')
            except (ApiError,CDPError) as exc:connected=False;error=scrub(str(exc))
            return dict(version=1,connected=connected,ready=connected and bool(pages),page_count=len(pages),transport=transport,error=error,accepting=self.accepting)
        if path=='/v1/schema':
            return {'actions':['browser.start','browser.connect','open','capture','download','activate'],'capture_formats':['html','text','markdown','links','images'],
                    'jobs':'POST /v1/jobs; GET /v1/jobs/{id}; POST /v1/jobs/{id}/retry or /cancel','events':'GET /v1/events?after=0&limit=100'}
        if path=='/v1/pages':
            return [dict(target_id=p.target_id,title=p.title,url=safe_url(p.url)) for p in self.session().pages()]
        if path=='/v1/events':
            try:return self.audit.events(int(query.get('after',['0'])[0]),int(query.get('limit',['100'])[0]))
            except ValueError:raise ApiError('INVALID_ARGUMENT','after 和 limit 必须是整数')
        if path=='/v1/jobs':
            with self.lock:return [copy.deepcopy(j) for j in list(self.jobs.values())[-100:]]
        if path.startswith('/v1/jobs/'):
            key=path.split('/')[-1]
            with self.lock:job=copy.deepcopy(self.jobs.get(key))
            if not job:raise ApiError('JOB_NOT_FOUND','任务不存在',status=404)
            if job.get('result_file'):
                result=Path(job['result_file'])
                if result.is_file() and result.stat().st_size<16*1024*1024:
                    job['result']=json.loads(result.read_text('utf-8'))
            return job
        raise ApiError('NOT_FOUND','接口不存在',status=404)

    def post(self,path,body):
        if path=='/v1/jobs':
            if set(body)-{'action','params'}:raise ApiError('UNKNOWN_FIELD','仅允许 action 和 params')
            return self.submit(body.get('action'),body.get('params',{}))
        if path.startswith('/v1/jobs/'):
            parts=path.strip('/').split('/')
            if len(parts)==4:
                if parts[-1]=='retry':return self.retry(parts[-2])
                if parts[-1]=='cancel':
                    with self.lock:
                        event=self.cancels.get(parts[-2]);job=self.jobs.get(parts[-2])
                    if job and job['status']=='waiting_for_human':
                        job.update(status='cancelled',finished=time.time());self._update(job)
                        return {'id':parts[-2],'cancel_requested':True}
                    if job and job['status'] not in ('queued','running'):raise ApiError('JOB_NOT_ACTIVE','任务已结束',status=409)
                    if not event:raise ApiError('JOB_NOT_ACTIVE','任务不在本次运行中',status=409)
                    event.set();return {'id':parts[-2],'cancel_requested':True}
        raise ApiError('NOT_FOUND','接口不存在',status=404)

    def submit(self,action,params,actor='api'):
        allowed={'browser.start':{'browser_key','mode'},'browser.connect':{'port'},'open':{'url'},'activate':{'target_id'},
                 'capture':{'url','target_id','formats','selector','max_chars','wait_seconds'},
                 'download':{'url','mode','quality','audio_format'}}
        if not isinstance(action,str) or action not in allowed:raise ApiError('UNKNOWN_ACTION','未知 action；请读取 /v1/schema')
        if not isinstance(params,dict) or set(params)-allowed[action]:raise ApiError('UNKNOWN_FIELD','参数包含不支持字段；不允许 JS、Cookie、认证头或任意保存路径')
        if 'url' in params:validate_url(params['url'])
        if 'port' in params and (type(params['port']) is not int or not 1<=params['port']<=65535):raise ApiError('INVALID_ARGUMENT','port 必须为 1–65535 的本机端口')
        if action=='browser.start' and params.get('mode','daily') not in ('daily','workspace'):raise ApiError('INVALID_ARGUMENT','mode 只能为 daily 或 workspace')
        for field in ('target_id','browser_key'):
            if field in params and (not isinstance(params[field],str) or not 1<=len(params[field])<=128):raise ApiError('INVALID_ARGUMENT',field+' 必须是长度 1–128 的字符串')
        if 'quality' in params and (not isinstance(params['quality'],str) or params['quality'] not in ('best','2160','1440','1080','720','480','360')):raise ApiError('INVALID_ARGUMENT','不支持的 quality')
        if action in ('open','download') and not params.get('url'):raise ApiError('INVALID_ARGUMENT','必须提供 url')
        if action=='capture':
            if not params.get('url') and not params.get('target_id'):raise ApiError('INVALID_ARGUMENT','capture 必须提供 url 或 target_id')
            formats=params.get('formats',['html','text','markdown','links','images'])
            if not isinstance(formats,list) or not formats or not all(f in ('html','text','markdown','links','images') for f in formats):raise ApiError('INVALID_ARGUMENT','不支持的 formats')
            if type(params.get('max_chars',200000)) is not int or not 100<=params.get('max_chars',200000)<=1000000:raise ApiError('INVALID_ARGUMENT','max_chars 范围为 100–1000000')
            if type(params.get('wait_seconds',1)) not in (int,float) or not 0<=params.get('wait_seconds',1)<=5:raise ApiError('INVALID_ARGUMENT','wait_seconds 范围为 0–5')
            if not isinstance(params.get('selector',''),str) or len(params.get('selector',''))>500:raise ApiError('INVALID_ARGUMENT','selector 必须是最多 500 字符的 CSS 选择器')
        if action=='download' and (params.get('mode','page') not in ('page','file') or params.get('audio_format','original') not in ('original','mp3','m4a')):raise ApiError('INVALID_ARGUMENT','不支持的下载模式或音频格式')
        key=uuid.uuid4().hex
        with self.lock:
            if not self.accepting:raise ApiError('SHUTTING_DOWN','接口正在停止',status=503)
            if self.busy_count()>=16:raise ApiError('QUEUE_FULL','最多允许 16 个待处理任务',status=429,retryable=True)
            if sum(j['status']=='waiting_for_human' for j in self.jobs.values())>=16:raise ApiError('HUMAN_QUEUE_FULL','待人工处理任务已达 16 个，请先处理或取消',status=429)
            job=dict(id=key,action=action,actor=actor,status='queued',created=time.time(),params=scrub(params))
            self.jobs[key]=job;self.requests[key]=(action,copy.deepcopy(params));self.cancels[key]=threading.Event()
            self._update(job)
            self.pool.submit(self._run,key,action,copy.deepcopy(params))
        return {'id':key,'status':'queued'}

    def retry(self,key,actor='api'):
        with self.lock:
            if key not in self.requests:raise ApiError('REQUEST_NOT_RESUMABLE','原始请求只保留在本次进程内，请重新提交',status=409)
            if self.jobs[key]['status'] in ('queued','running'):raise ApiError('JOB_ALREADY_ACTIVE','任务仍在执行',status=409)
            action,params=self.requests[key]
        self.audit.record(actor,'job.retry',details={'id':key})
        result=self.submit(action,params,actor)
        with self.lock:
            old=self.jobs[key];old.update(status='retried',superseded_by=result['id']);self._update(old)
        return result

    def busy_count(self):
        with self.lock:return sum(j['status'] in ('queued','running') for j in self.jobs.values())

    def cancel_all(self):
        with self.lock:
            self.accepting=False
            for event in self.cancels.values():event.set()

    def close(self):
        self.cancel_all()
        if self.server:self.server.shutdown();self.server.server_close()
        self.pool.shutdown(wait=False)
        try:
            if json.loads(self.connection_path.read_text('utf-8')).get('base_url')==self.base_url:self.connection_path.unlink(missing_ok=True)
            self.credential_path.unlink(missing_ok=True)
        except (OSError,ValueError,AttributeError):pass
        self.audit.record('system','api.stopped')

    def _update(self,job):
        self.audit.save_job(job)
        self.audit.record(job['actor'],'job.'+job['action'],job['status'],{k:v for k,v in job.items() if k not in ('params',)},job['id'])
        self.on_event(copy.deepcopy(job))

    def _run(self,key,action,params):
        job=self.jobs[key];cancel=self.cancels[key]
        try:
            if cancel.is_set():raise DownloadCancelled()
            job['status']='running';self._update(job)
            result=self._execute(action,params,cancel,key)
            folder=Path(self.output_dir())/'AI采集'/key;folder.mkdir(parents=True,exist_ok=True)
            result_file=folder/'result.json';result_file.write_text(json.dumps(scrub(result),ensure_ascii=False),encoding='utf-8')
            job.update(status='done',result_file=str(result_file),saved=result.get('saved',{}))
        except DownloadCancelled:
            job.update(status='cancelled',error=ApiError('CANCELLED','任务已取消','execution',409,True,'可重新提交').data)
        except Exception as exc:
            error=exc if isinstance(exc,ApiError) else self.error(exc,action)
            job.update(status='waiting_for_human' if error.human else 'failed',error=scrub(error.data))
            if error.human:self.notify(dict(job_id=key,action=action,url=safe_url(params.get('url','')),target_id=job.get('target_id',''),error=scrub(error.data)))
        finally:
            job['finished']=time.time();self._update(job)
            with self.lock:
                # 结果在磁盘，内存只保留最近任务摘要；待人工任务仍可重试。
                done=[k for k,j in self.jobs.items() if j['status'] not in ('queued','running','waiting_for_human')]
                for old in done[:-100]:self.jobs.pop(old,None);self.requests.pop(old,None);self.cancels.pop(old,None)

    def error(self,exc,stage):
        message=str(scrub(str(exc)))[:1500]
        if 'BROWSER_DEBUG_UNAVAILABLE' in message:return ApiError('BROWSER_DEBUG_UNAVAILABLE',message,'browser',503,True,'前台连接已打开的调试浏览器，或关闭该工作区窗口后重新启动；不需要关闭日常浏览器')
        if isinstance(exc,CDPError):return ApiError('BROWSER_PROTOCOL_ERROR',message,stage,502,True,'检查浏览器连接后重试',{'exception':type(exc).__name__})
        lower=message.lower()
        status=getattr(getattr(exc,'response',None),'status_code',None)
        if status in (401,403) or any(t in lower for t in ('http error 401','http error 403')):
            code='LOGIN_REQUIRED' if status==401 or 'http error 401' in lower else 'ACCESS_DENIED'
            return ApiError(code,message,stage,412,True,'请人类在浏览器检查登录、权限或验证提示',{'exception':type(exc).__name__,'http_status':status},True)
        if status==429:return ApiError('RATE_LIMITED',message,stage,429,True,'请等待后重试',{'http_status':429})
        if 'timeout' in type(exc).__name__.lower():return ApiError('NETWORK_TIMEOUT',message or '网络超时',stage,504,True,'检查网络后重试',{'exception':type(exc).__name__})
        if any(t in lower for t in ('sign in','login required','please log in','需要登录','http error 401')):
            return ApiError('LOGIN_REQUIRED',message,stage,412,True,'请人类在浏览器登录后重试',{'exception':type(exc).__name__},True)
        return ApiError('OPERATION_FAILED',message or '操作失败',stage,500,False,'根据具体错误检查站点、网络、权限或依赖',{'exception':type(exc).__name__})

    def _execute(self,action,p,cancel,key):
        if action=='browser.connect':
            from ..browser import launcher
            from ..browser.session import BrowserSession
            from ..config import app_data_dir
            with self.browser_lock:
                try:
                    current=self.session();pages=current.pages(timeout=3)
                    if pages and not p.get('port'):return {'connected':True,'ready':True,'page_count':len(pages),'reused':True}
                except CDPError:pass
                except ApiError:pass
                bridges=self.bridge_provider()
                if not p.get('port') and bridges:
                    self.owned=bridges[0];self.audit.observe(self.owned);self.on_connect(self.owned,None)
                    pages=self.owned.pages(timeout=3)
                    return {'connected':True,'ready':bool(pages),'page_count':len(pages),'transport':'extension'}
                if p.get('port'):
                    try:ws=launcher.endpoint(p['port'],2)
                    except Exception as exc:raise ApiError('BROWSER_CONNECT_FAILED',str(exc),'browser',502,True,'确认该本机端口已经启用 Chromium 调试') from exc
                else:
                    found=launcher.discover_running(profiles=list((app_data_dir()/'profiles').glob('*')))
                    if not found:raise ApiError('BROWSER_DEBUG_NOT_FOUND','没有发现已启用调试的浏览器；普通窗口不能通过 CDP 直接接管','browser',409,True,'在前台启动并连接工作区浏览器，或手动启用调试后提供 port')
                    if len(found)>1:raise ApiError('BROWSER_SELECTION_REQUIRED','发现多个浏览器，请提供 port','browser',409,True,'从 details.ports 选择本机端口',details={'ports':[x['port'] for x in found]})
                    ws=found[0]['ws_url']
                self.owned=BrowserSession(ws);self.audit.observe(self.owned);self.on_connect(self.owned,None)
                pages=self.owned.pages()
                return {'connected':True,'ready':bool(pages),'page_count':len(pages),'message':None if pages else '此调试会话没有可捕捉网页，可能只有内部页面；日常窗口请使用扩展配对','pages':[{'target_id':x.target_id,'url':safe_url(x.url),'title':x.title} for x in pages]}
        if action=='browser.start':
            from ..browser.discover import discover_browsers
            from ..browser import launcher
            from ..browser.session import BrowserSession
            from ..config import profile_dir
            with self.browser_lock:
                try:
                    current=self.session();pages=current.pages(timeout=3)
                    return {'connected':True,'ready':bool(pages),'page_count':len(pages),'transport':getattr(current,'kind','cdp')}
                except ApiError:pass
                if p.get('mode','daily')=='daily':
                    bridges=self.bridge_provider()
                    if bridges:
                        self.owned=bridges[0];self.audit.observe(self.owned);self.on_connect(self.owned,None)
                        pages=self.owned.pages(timeout=3)
                        return {'connected':True,'ready':bool(pages),'page_count':len(pages),'transport':'extension'}
                    raise ApiError('BROWSER_BRIDGE_REQUIRED','日常浏览器尚未配对扩展；不会另建空白浏览器账号环境','browser',409,True,'请人类在软件点击“日常浏览器配对 / 安装说明”；需要独立环境时显式指定 mode=workspace',human=True)
                browsers=discover_browsers();info=next((b for b in browsers if b.key==p.get('browser_key')),None) if p.get('browser_key') else next(iter(browsers),None)
                if not info:raise ApiError('BROWSER_NOT_FOUND','未发现指定 Chromium 浏览器','browser',404,False,'请在前台手动指定浏览器路径')
                self.owned=BrowserSession(launcher.connect_or_launch(info.path,profile_dir(info.key)));self.profile_key=info.key;self.audit.observe(self.owned)
                self.vault.restore(self.owned);self.on_connect(self.owned,info)
                pages=self.owned.pages()
                return {'connected':True,'ready':bool(pages),'page_count':len(pages),'browser':info.name,'mode':'workspace'}
        session=self.session()
        if action=='open':
            target=session.client.send('Target.createTarget',{'url':p['url']})['targetId'];self.jobs[key]['target_id']=target
            return {'target_id':target,'url':safe_url(p['url'])}
        if action=='activate':
            session.client.send('Target.activateTarget',{'targetId':p.get('target_id','')});return {'activated':True}
        if action=='capture':return self._capture(session,p,cancel,key)
        if action=='download':
            from ..download.http_dl import download_file,guess_extension
            from ..download.ytdlp_dl import download
            from ..download.cookies import write_netscape
            folder=Path(self.output_dir())/'AI采集'/key;folder.mkdir(parents=True,exist_ok=True)
            if p.get('mode','page')=='file':
                output=download_file(p['url'],folder/('resource'+guess_extension(p['url'])),headers={'Cookie':session.cookie_header(p['url']),'User-Agent':UA},cancel=cancel)
            else:
                with tempfile.TemporaryDirectory(prefix='rg-api-cookie-') as temp:
                    cookie_file=write_netscape(session.cookies(),Path(temp)/'cookies.txt')
                    output=download(p['url'],folder,quality=str(p.get('quality','best')),audio_format=p.get('audio_format','original'),cookie_file=cookie_file,cancel=cancel)
            self.vault.save(session)
            return {'saved':{'download':str(output)},'bytes':output.stat().st_size}
        raise ApiError('UNKNOWN_ACTION','未知操作')

    def _capture(self,session,p,cancel,key):
        target=p.get('target_id')
        reuse=False
        if not target and p.get('url'):
            existing=next((x for x in session.pages() if x.url.split('#')[0].rstrip('/')==p['url'].split('#')[0].rstrip('/')),None)
            if existing:target=existing.target_id;reuse=True
        if not target:target=session.client.send('Target.createTarget',{'url':'about:blank'})['targetId']
        self.jobs[key]['target_id']=target
        sid=session.attach(target);status={'value':None};frame={'id':None}
        def response(event):
            data=event.get('params',{})
            if event.get('sessionId')==sid and event.get('method')=='Network.responseReceived' and data.get('type')=='Document' and (not frame['id'] or data.get('frameId')==frame['id']):status['value']=int(data.get('response',{}).get('status',0))
        unsubscribe=session.on_event(response)
        try:
            for method in ('Page.enable','Runtime.enable','Network.enable'):session.client.send(method,{},sid)
            frame['id']=session.client.send('Page.getFrameTree',{},sid).get('frameTree',{}).get('frame',{}).get('id')
            session.client.send('Runtime.addBinding',{'name':'__rgAudit'},sid)
            session.client.send('Page.addScriptToEvaluateOnNewDocument',{'source':AUDIT_JS},sid)
            if p.get('url') and not reuse:
                navigation=session.client.send('Page.navigate',{'url':p['url']},sid)
                if navigation.get('errorText'):raise ApiError('NAVIGATION_FAILED',navigation['errorText'],'navigation',502,True,'检查网络、地址或证书错误')
            deadline=time.monotonic()+30
            while True:
                if cancel.is_set():raise DownloadCancelled()
                try:
                    ready=session.evaluate(sid,'document.readyState',timeout=3)
                    if ready=='complete':break
                    if ready=='interactive' and session.evaluate(sid,"(document.body?.innerText||'').trim().length>=80",timeout=3):break
                except (RuntimeError,CDPError):pass
                if time.monotonic()>deadline:raise ApiError('NAVIGATION_TIMEOUT','网页 30 秒内未完成加载','navigation',504,True,'检查网络或对已有 target_id 重新采集')
                time.sleep(.1)
            cancel.wait(p.get('wait_seconds',1))
            if cancel.is_set():raise DownloadCancelled()
            session.evaluate(sid,AUDIT_JS)
            options=json.dumps({'selector':p.get('selector',''),'max_chars':p.get('max_chars',200000)})
            expression="(()=>{try{return ("+CAPTURE_JS+")("+options+")}catch(e){return {error:'INVALID_SELECTOR',detail:String(e.message)}}})()"
            snapshot=session.evaluate(sid,expression)
            if not isinstance(snapshot,dict):raise ApiError('EMPTY_RESULT','没有返回页面内容','extraction',502,True,'稍后重新采集')
            if snapshot.get('error'):raise ApiError(snapshot['error'],snapshot.get('detail') or '选择器未匹配内容','extraction',400,False,'修正 CSS selector')
            warnings=[]
            try:
                self.vault.save(session)
                cookies=session.cookies([snapshot['url']])
                encoded=json.dumps(snapshot,ensure_ascii=False)
                for c in cookies:
                    value=c.get('value','')
                    if len(value)>=6:
                        encoded=encoded.replace(json.dumps(value,ensure_ascii=False)[1:-1],'[REDACTED]')
                snapshot=json.loads(encoded)
            except Exception:
                warnings.append('COOKIE_VAULT_FAILED：登录状态未加密保存，请检查本机权限；不会改为明文保存')
            access=access_state(snapshot,status['value'])
            if access:access.data['details'].update(document_status=status['value'],title=snapshot.get('title',''),target_id=target)
            snapshot=scrub(snapshot)
            folder=Path(self.output_dir())/'AI采集'/key;folder.mkdir(parents=True,exist_ok=True)
            formats=p.get('formats',['html','text','markdown','links','images']);saved={};result={k:snapshot[k] for k in ('url','title','truncated')}
            result.update(target_id=target,document_status=status['value'],warnings=warnings,source_kind='sanitized_rendered_dom',access='available' if not access else access.data['code'])
            result['reused_page']=reuse or bool(p.get('target_id') and not p.get('url'))
            for field in ('site_profile','content_selector','items','frames'):
                result[field]=snapshot.get(field)
            result['warnings'].extend(snapshot.get('extraction_warnings',[]))
            from ..capture.text import save_markdown
            for fmt in formats:
                if fmt=='markdown':
                    path=save_markdown(snapshot,folder);result['markdown']=path.read_text('utf-8')
                elif fmt in ('html','text'):
                    path=folder/('source.html' if fmt=='html' else 'text.txt');path.write_text(snapshot[fmt],encoding='utf-8');result[fmt]=snapshot[fmt]
                else:
                    path=folder/(fmt+'.json');path.write_text(json.dumps(snapshot[fmt],ensure_ascii=False),encoding='utf-8');result[fmt]=snapshot[fmt]
                saved[fmt]=str(path)
            result['saved']=saved
            if access:
                partial=folder/'result.json';partial.write_text(json.dumps(result,ensure_ascii=False),encoding='utf-8')
                self.jobs[key].update(result_file=str(partial),saved=saved)
                raise access
            if not snapshot.get('text','').strip() and not snapshot.get('html','').strip():raise ApiError('EMPTY_CONTENT','页面没有可提取内容','extraction',422,True,'检查网页加载状态')
            return result
        finally:
            if callable(unsubscribe):unsubscribe()
            session.detach(sid)
