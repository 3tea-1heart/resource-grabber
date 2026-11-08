const status=document.getElementById('status');
const show=result=>{status.textContent=result?.connected?'已连接桌面软件，已有页面可直接使用。':(result?.error||'尚未连接。请保持桌面软件运行。');};
document.getElementById('connect').onclick=()=>{
 status.textContent='正在连接…';
 chrome.runtime.sendMessage({type:'connect',code:document.getElementById('code').value.trim(),port:document.getElementById('port').value},show);
};
document.getElementById('disconnect').onclick=()=>chrome.runtime.sendMessage({type:'disconnect'},show);
chrome.runtime.sendMessage({type:'status'},show);
