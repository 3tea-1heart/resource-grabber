// 浏览器扩展桥；仅向通过配对的本机桌面程序传递调试请求。
let socket=null, connected=false, connecting=false, paused=false, sequence=0;
let volatileToken='';
const sessions=new Map(), attached=new Map(), tabQueues=new Map();
async function withTab(id,work){
 const previous=tabQueues.get(id)||Promise.resolve();
 let release;const current=new Promise(resolve=>{release=resolve;});tabQueues.set(id,current);
 await previous.catch(()=>{});
 try{return await work();}
 finally{release();if(tabQueues.get(id)===current)tabQueues.delete(id);}
}
const call=(owner,name,...args)=>new Promise((resolve,reject)=>{
  owner[name](...args,result=>chrome.runtime.lastError?reject(new Error(chrome.runtime.lastError.message)):resolve(result));
});
const emit=message=>{if(socket?.readyState===WebSocket.OPEN)socket.send(JSON.stringify(message));};
const targetId=id=>'tab-'+id;
function tabId(value){const match=/^tab-(\d+)$/.exec(value||'');if(!match)throw new Error('INVALID_TARGET：标签页标识无效');return Number(match[1]);}
const info=tab=>({targetId:targetId(tab.id),type:'page',title:tab.title||'',url:tab.url||'',attached:attached.has(tab.id)});
async function attach(id){
 return withTab(id,async()=>{
 if(!attached.has(id)){
  const operation=call(chrome.debugger,'attach',{tabId:id},'1.3');attached.set(id,operation);
  try{await operation;}catch(e){attached.delete(id);throw new Error('TAB_ATTACH_FAILED：'+e.message+'；请检查此浏览器是否支持 debugger 扩展权限、是否已打开开发者工具。');}
 }else await attached.get(id);
 const sid='rg:'+id+':'+(++sequence);sessions.set(sid,id);return sid;
 });
}
async function detach(sid){
 const id=sessions.get(sid);if(id===undefined)return;
 return withTab(id,async()=>{
 sessions.delete(sid);
 if(id!==undefined&&![...sessions.values()].includes(id)){
  attached.delete(id);try{await call(chrome.debugger,'sendCommand',{tabId:id},'Runtime.evaluate',{expression:'window.__rgVisualStop?.()'});}catch(e){}
  try{await call(chrome.debugger,'detach',{tabId:id});}catch(e){}
 }
 });
}
async function cleanup(){for(const sid of [...sessions.keys()])await detach(sid);}
async function command(message){
 const p=message.params||{},method=message.method;
 if(method==='Target.setDiscoverTargets')return {};
 if(method==='Target.getTargets')return {targetInfos:(await call(chrome.tabs,'query',{})).map(info)};
 if(method==='Target.attachToTarget')return {sessionId:await attach(tabId(p.targetId))};
 if(method==='Target.detachFromTarget'){await detach(p.sessionId);return {};}
 if(method==='Target.createTarget'){
  if(!/^(https?:\/\/|about:blank$)/.test(p.url||''))throw new Error('INVALID_URL：只允许网页地址');
  const windows=await call(chrome.windows,'getAll',{windowTypes:['normal']});
  if(!windows.length){
   const window=await call(chrome.windows,'create',{url:p.url,focused:false});return {targetId:targetId(window.tabs[0].id)};
  }
  const chosen=windows.find(w=>w.focused)||windows[0];
  const tab=await call(chrome.tabs,'create',{url:p.url,active:false,windowId:chosen.id});return {targetId:targetId(tab.id)};
 }
 if(method==='Target.activateTarget'){
  const tab=await call(chrome.tabs,'update',tabId(p.targetId),{active:true});await call(chrome.windows,'update',tab.windowId,{focused:true});return {};
 }
 if(method==='Target.closeTarget'){await call(chrome.tabs,'remove',tabId(p.targetId));return {success:true};}
 if(['Network.getAllCookies','Storage.getCookies','Network.getCookies'].includes(method)){
  const cookies=await call(chrome.cookies,'getAll',{});
  const matches=(c,u)=>{try{const v=new URL(u),d=c.domain.replace(/^\./,'');return (c.hostOnly?v.hostname===d:v.hostname===d||v.hostname.endsWith('.'+d))&&(!c.secure||v.protocol==='https:');}catch(e){return false;}};
  return {cookies:cookies.filter(c=>!p.urls?.length||p.urls.some(u=>matches(c,u))).map(c=>({...c,expires:c.expirationDate??-1,httpOnly:c.httpOnly}))};
 }
 if(method==='Browser.close')throw new Error('OPERATION_NOT_ALLOWED：扩展桥不会关闭你的日常浏览器');
 const id=sessions.get(message.sessionId);
 if(id===undefined)throw new Error('SESSION_NOT_FOUND：页面捕捉会话已失效，请重新附加');
 // 仅开放素材捕捉器已有功能需要的协议域，拒绝任意浏览器级命令。
 if(!/^(Page|Runtime|Network|DOM|IO|Media)\./.test(method))throw new Error('UNSUPPORTED_COMMAND：'+method);
 return await call(chrome.debugger,'sendCommand',{tabId:id},method,p);
}
chrome.debugger.onEvent.addListener((source,method,params)=>{
 for(const [sid,id] of sessions)if(id===source.tabId)emit({method,params,sessionId:sid});
});
chrome.debugger.onDetach.addListener((source,reason)=>{
 attached.delete(source.tabId);
 for(const [sid,id] of [...sessions])if(id===source.tabId){sessions.delete(sid);emit({method:'Target.detachedFromTarget',params:{sessionId:sid,reason}});}
});
chrome.tabs.onUpdated.addListener((id,change,tab)=>{if(change.url||change.title)emit({method:'Target.targetInfoChanged',params:{targetInfo:info(tab)}});});
chrome.tabs.onRemoved.addListener(id=>emit({method:'Target.targetDestroyed',params:{targetId:targetId(id)}}));

async function connect(code='',portOverride=0){
 if(connecting||connected)return {connected};connecting=true;paused=false;
 try{
 const saved=await call(chrome.storage.local,'get',['bridgePort','enabled']);
 const credential=chrome.storage.session?await call(chrome.storage.session,'get','bridgeToken'):{bridgeToken:volatileToken};
 if(!code&&!credential.bridgeToken){connecting=false;return {connected:false,error:'首次连接或浏览器完全退出后，请在桌面软件取得新的配对码。'};}
 const ports=portOverride?[portOverride]:[...new Set([saved.bridgePort,...Array.from({length:11},(_,i)=>18765+i)].filter(Boolean))];
 let lastError='未发现桌面程序，请先启动素材捕捉器';
 for(const port of ports){
  if(paused)break;
  const result=await new Promise(resolve=>{
   const ws=new WebSocket('ws://127.0.0.1:'+port);let ready=false,finished=false;
   const finish=value=>{if(finished)return;finished=true;clearTimeout(timer);resolve(value);};
   const timer=setTimeout(()=>{ws.close();finish({error:'连接超时'});},3500);
   ws.onopen=()=>ws.send(JSON.stringify({...(code?{code}:{token:credential.bridgeToken}),name:navigator.userAgentData?.brands?.map(x=>x.brand).join(' / ')||'日常浏览器'}));
   ws.onerror=()=>finish({error:'桌面连接未就绪'});
   ws.onclose=()=>{
    if(ready&&socket===ws){socket=null;connected=false;cleanup();chrome.action.setBadgeText({text:''});}
    finish({error:lastError});
   };
   ws.onmessage=async event=>{
    if(finished&&!ready)return;
    if(paused&&!ready){ws.close();finish({error:'已停用连接'});return;}
    let message;try{message=JSON.parse(event.data);}catch(e){return;}
    if(!ready){
     if(message.type==='error'){lastError=message.message;ws.close();finish({error:lastError});return;}
     if(!['paired','authenticated'].includes(message.type))return;
     ready=true;socket=ws;connected=true;
     volatileToken=message.token||credential.bridgeToken;
     try{
      if(chrome.storage.session)await call(chrome.storage.session,'set',{bridgeToken:volatileToken});
      await call(chrome.storage.local,'set',{bridgePort:port,enabled:true});
     }catch(e){
      if(socket===ws){socket=null;connected=false;}
      ready=false;ws.close();finish({error:'EXTENSION_STORAGE_FAILED：'+String(e.message||e)});return;
     }
     chrome.action.setBadgeText({text:'ON'});chrome.action.setBadgeBackgroundColor({color:'#16845b'});
     finish({connected:true,port});return;
    }
    if(message.id){
     try{const result=await command(message);ws.send(JSON.stringify({id:message.id,result:result||{}}));}
     catch(e){if(ws.readyState===WebSocket.OPEN)ws.send(JSON.stringify({id:message.id,error:{message:String(e.message||e)}}));}
    }
   };
  });
  if(result.connected){connecting=false;return result;}
  lastError=result.error;
 }
 connecting=false;return {connected:false,error:lastError};
 }catch(e){return {connected:false,error:'EXTENSION_CONNECT_FAILED：'+String(e.message||e)};}
 finally{connecting=false;}
}
chrome.runtime.onMessage.addListener((message,sender,reply)=>{
 if(sender.id!==chrome.runtime.id)return;
 if(message.type==='status'){reply({connected,connecting});return;}
 if(message.type==='connect'){
  connect(message.code||'',Number(message.port)||0).then(reply);return true;
 }
 if(message.type==='disconnect'){
  paused=true;socket?.close();cleanup();call(chrome.storage.local,'set',{enabled:false}).then(()=>reply({connected:false}));return true;
 }
});
// 定时重连不打开新窗口；桌面程序再次运行后自动连接现有浏览器。
chrome.alarms.create('reconnect',{periodInMinutes:1});
chrome.alarms.onAlarm.addListener(async()=>{const s=await call(chrome.storage.local,'get','enabled');if(s.enabled&&!paused&&!connected)connect();});
call(chrome.storage.local,'remove','bridgeToken').then(()=>call(chrome.storage.local,'get','enabled')).then(s=>{if(s.enabled)connect();});
