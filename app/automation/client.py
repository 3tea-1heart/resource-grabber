"""AI 客户端：在本机内部解密认证，不打印令牌或 Cookie。"""
from __future__ import annotations
import argparse
import json
import time
import urllib.request
import urllib.error
from pathlib import Path
from ..config import app_data_dir
from .security import unprotect_json,scrub

class Client:
    def __init__(self,connection_file=None):
        path=Path(connection_file) if connection_file else app_data_dir()/'api'/'connection.json'
        info=json.loads(path.read_text('utf-8'))
        self.base_url=info['base_url'];self._token=unprotect_json(Path(info['credential_file']))['token']
        if not self.base_url.startswith('http://127.0.0.1:'):
            raise ValueError('仅接受本机接口描述')

    def request(self,method,path,body=None):
        if not path.startswith('/v1/') or path.startswith('//'):
            raise ValueError('接口路径必须位于 /v1/')
        data=json.dumps(body,ensure_ascii=False).encode('utf-8') if body is not None else None
        req=urllib.request.Request(self.base_url+path,data=data,method=method,
             headers={'Authorization':'Bearer '+self._token,'Content-Type':'application/json'})
        try:
            with urllib.request.urlopen(req,timeout=45) as response:return json.load(response)
        except urllib.error.HTTPError as exc:
            return json.loads(exc.read().decode('utf-8'))
        except (OSError,ValueError) as exc:
            return {'ok':False,'error':{'code':'CLIENT_TRANSPORT_ERROR','message':scrub(str(exc)),'stage':'client','retryable':True}}

    def submit(self,action,params=None):
        return self.request('POST','/v1/jobs',{'action':action,'params':params or {}})

    def wait(self,job_id,timeout=90):
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            response=self.request('GET','/v1/jobs/'+job_id)
            if not response.get('ok') or response['data']['status'] not in ('queued','running'):
                return response
            time.sleep(.3)
        return {'ok':False,'error':{'code':'CLIENT_WAIT_TIMEOUT','message':'等待超时，任务仍可继续查询','job_id':job_id,'stage':'client','retryable':True}}

def main():
    parser=argparse.ArgumentParser(description='ResourceGrabber 本机 AI 接口客户端')
    parser.add_argument('action',choices=['health','pages','capture','open','download','browser.start','browser.connect','job','events'])
    parser.add_argument('value',nargs='');parser.add_argument('--summary',action='store_true')
    args=parser.parse_args()
    try:client=Client()
    except (OSError,ValueError,RuntimeError) as exc:
        print(json.dumps({'ok':False,'error':{'code':'CLIENT_CONNECTION_UNAVAILABLE','message':scrub(str(exc)),
              'stage':'client','retryable':True,'suggested_action':'先启动软件并启用 AI 接口；不要手动打印凭据'}},ensure_ascii=False,indent=2))
        return 1
    if args.action in ('health','pages','events'):response=client.request('GET','/v1/'+args.action)
    elif args.action=='job':response=client.request('GET','/v1/jobs/'+args.value)
    else:
        params={'url':args.value} if args.value else {}
        if args.action=='browser.connect' and args.value:
            try:params={'port':int(args.value)}
            except ValueError:parser.error('browser.connect 的参数必须为本机端口整数')
        response=client.submit(args.action,params)
        if response.get('ok'):response=client.wait(response['data']['id'])
    if args.summary and response.get('ok') and isinstance(response.get('data'),dict):
        result=response['data'].get('result',{})
        response['data']['result']={k:v for k,v in result.items() if k not in ('html','text','markdown','links','images')}
    print(json.dumps(scrub(response),ensure_ascii=False,indent=2))
    return 0 if response.get('ok') and (not isinstance(response.get('data'),dict) or response['data'].get('status') not in ('failed','waiting_for_human','cancelled')) else 1
if __name__=='__main__':raise SystemExit(main())
