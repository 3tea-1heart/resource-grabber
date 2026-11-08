"""网页内资源选择器；仅在用户开启时安装，Escape 可退出。"""
VISUAL_JS=r"""(nonce => {
 window.__rgVisualStop?.();
 const host=document.createElement('div');host.id='__rg_visual_panel';
 host.style.cssText='position:fixed;right:16px;top:16px;z-index:2147483647;';
 const shadow=host.attachShadow({mode:'closed'});
 shadow.innerHTML='<style>:host{all:initial}div{font:14px sans-serif;background:#162135;color:white;padding:14px;border-radius:10px;box-shadow:0 4px 20px #0008;max-width:320px}button{padding:7px;margin:7px 5px 0 0;cursor:pointer}small{display:block;line-height:1.6}</style><div><b>素材捕捉器 · 网页下载模式</b><small>高亮元素可点击下载；Esc 退出。视频交给软件解析，文字片段保存为 Markdown。</small><button id="text">选择文字：关</button><button id="exit">退出下载模式</button><small id="status"></small></div>';
 document.documentElement.append(host);
 const style=document.createElement('style');style.textContent='.__rg_dl_mark{outline:2px dashed #10b981!important;outline-offset:2px!important;cursor:crosshair!important}.__rg_dl_mark:hover{outline:3px solid #f59e0b!important}';document.documentElement.append(style);
 let textMode=false,stopped=false,scheduled=false;
 const marked=new Set();
 const emit=data=>{if(typeof window.__rgDownload==='function')window.__rgDownload(JSON.stringify({...data,nonce,page_url:location.href}));};
 function refresh(){
  scheduled=false;if(stopped)return;
  for(const el of marked)el.classList.remove('__rg_dl_mark');marked.clear();
  const selector='img,video,audio,a[href]'+(textMode?',p,h1,h2,h3,blockquote,pre':'');
  for(const el of Array.from(document.querySelectorAll(selector)).slice(0,5000)){
   if(el===host||host.contains(el)||!el.getClientRects().length)continue;
   if(el.tagName==='A'&&!/\.(mp4|webm|m3u8|mpd|mp3|m4a|wav|flac|jpg|jpeg|png|webp|gif|pdf)([?#]|$)/i.test(el.href))continue;
   if(el.tagName==='IMG'&&(el.naturalWidth||el.width)<40)continue;
   if(['P','H1','H2','H3','BLOCKQUOTE','PRE'].includes(el.tagName)&&!(el.innerText||'').trim())continue;
   el.classList.add('__rg_dl_mark');marked.add(el);
  }
  const message=`已高亮 ${marked.size} 项。动态加载后自动更新；跨域嵌入页请单独打开。`;
  if(shadow.getElementById('status').textContent!==message)shadow.getElementById('status').textContent=message;
 }
 const observer=new MutationObserver(records=>{
  if(records.every(r=>r.target===host||host.contains(r.target)))return;
  if(!scheduled){scheduled=true;setTimeout(refresh,250);}
 });
 observer.observe(document.documentElement,{subtree:true,childList:true,attributes:true,attributeFilter:['src','srcset','href']});
 function stop(){
  if(stopped)return;stopped=true;observer.disconnect();
  for(const el of marked)el.classList.remove('__rg_dl_mark');marked.clear();
  document.removeEventListener('click',click,true);document.removeEventListener('keydown',key,true);
  host.remove();style.remove();delete window.__rgVisualStop;emit({kind:'mode_closed'});
 }
 function key(e){if(e.key==='Escape'){e.preventDefault();stop();}}
 function click(e){
  if(e.composedPath().includes(host))return;
  const el=e.target.closest?.('.__rg_dl_mark');if(!el)return;
  e.preventDefault();e.stopImmediatePropagation();
  let kind='text',url='';
  if(el.tagName==='IMG'){kind='image';url=el.currentSrc||el.getAttribute('data-src')||el.src;}
  else if(['VIDEO','AUDIO'].includes(el.tagName)){kind=el.tagName==='VIDEO'?'video':'audio';url=el.currentSrc||el.src;}
  else if(el.tagName==='A'){url=el.href;kind=/\.(jpg|jpeg|png|webp|gif)([?#]|$)/i.test(url)?'image':(/\.(mp3|m4a|wav|flac)([?#]|$)/i.test(url)?'audio':'file');}
  if(kind==='text'&&el.closest('form,[contenteditable=true]')){shadow.getElementById('status').textContent='输入表单不作为文字素材保存';return;}
  emit({kind,url,title:(el.alt||el.title||document.title).slice(0,150),text:kind==='text'?(el.innerText||'').slice(0,100000):''});
  shadow.getElementById('status').textContent='已交给软件处理，请在任务列表查看结果。';
 }
 shadow.getElementById('text').onclick=()=>{textMode=!textMode;shadow.getElementById('text').textContent='选择文字：'+(textMode?'开':'关');refresh();};
 shadow.getElementById('exit').onclick=stop;
 document.addEventListener('click',click,true);document.addEventListener('keydown',key,true);
 window.__rgVisualStop=stop;refresh();return {enabled:true,count:marked.size};
})"""
