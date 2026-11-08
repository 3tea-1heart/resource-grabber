"""仅提供固定的采集脚本，不开放任意 JavaScript 执行。"""
AUDIT_JS=r"""(() => {
if(window.__rgAuditInstalled)return;window.__rgAuditInstalled=true;
let last=0;
for(const type of ['click','submit','change'])document.addEventListener(type,e=>{
const now=Date.now();if(now-last<200)return;last=now;
if(typeof window.__rgAudit==='function')window.__rgAudit(JSON.stringify({type,tag:e.target.tagName||'',url:location.href}));
},true);
})()"""

from .sites import SITE_JS

CAPTURE_JS=r"""(options => {
 const site=(__SITE__)();
 const original = options.selector ? document.querySelector(options.selector) : site.root;
 if(!original)return {error:'SELECTOR_NOT_FOUND'};
 if(original.matches('script,input,textarea,meta'))return {error:'SENSITIVE_NODE',detail:'请选择正文节点，不能导出脚本或输入字段'};
 const clone=original.cloneNode(true);
 clone.querySelectorAll('script,input,textarea,template,object,embed,meta[http-equiv],meta[name*=token],meta[name*=csrf]').forEach(e=>e.remove());
 const secret=/cookie|authorization|password|secret|token|session|csrf|xsrf|signature|ticket|^code$|^key$|^sign$/i;
 const safeUrl=value=>{try{const u=new URL(value,location.href);for(const k of Array.from(u.searchParams.keys()))if(secret.test(k))u.searchParams.set(k,'[REDACTED]');u.username='';u.password='';return u.href;}catch(e){return '';}};
 for(const el of [clone,...clone.querySelectorAll('*')])for(const a of Array.from(el.attributes||[])){
  if(secret.test(a.name)||a.name.startsWith('on')||a.name==='nonce'||a.name==='srcset'||a.name==='srcdoc')el.removeAttribute(a.name);
  else if(['href','src','action','poster','data-src'].includes(a.name))el.setAttribute(a.name,safeUrl(a.value));
 }
 const links=Array.from(original.querySelectorAll('a[href]')).slice(0,2000).map(e=>({text:(e.innerText||'').slice(0,200),url:safeUrl(e.href)}));
 const images=Array.from(original.querySelectorAll('img')).slice(0,1000).map(e=>({url:safeUrl(e.currentSrc||e.getAttribute('data-src')||e.src),width:e.naturalWidth,height:e.naturalHeight,alt:(e.alt||'').slice(0,200)}));
 const text=(original.innerText||original.textContent||'');const html=clone.outerHTML;
 return {url:safeUrl(location.href),title:document.title,ready:document.readyState,text:text.slice(0,options.max_chars),html:html.slice(0,options.max_chars),links,images,
  site_profile:site.site,content_selector:options.selector||site.selector,
  items:site.items.map(x=>({text:x.text,url:safeUrl(x.url)})),frames:site.frames.map(x=>({url:safeUrl(x.url),accessible:x.accessible})),
  extraction_warnings:site.frames.some(x=>!x.accessible)?['存在跨域或不可访问 iframe；可使用对应网页 URL 单独打开并采集']:[],
  truncated:{text:text.length>options.max_chars,html:html.length>options.max_chars},password_form:Array.from(document.querySelectorAll('input[type=password]')).some(e=>e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden'),
  article_length:(document.querySelector('#js_content,article,.rich_media_content,.article-holder')?.innerText||'').length};
})""".replace('__SITE__',SITE_JS)
