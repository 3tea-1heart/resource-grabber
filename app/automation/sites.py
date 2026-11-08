"""热门站点的可见正文提取，不读取应用内部令牌或隐藏邮件数据。"""
SITE_JS=r"""(() => {
 const host=location.hostname;
 const profiles=[
  ['youtube',/(^|\.)youtube\.com$/,['ytd-watch-flexy #primary','#description-inline-expander','ytd-rich-grid-renderer','ytd-search','main']],
  ['bilibili',/(^|\.)bilibili\.com$/,['.video-container-v1','.video-container','.article-holder','#app main','main']],
  ['wechat',/^mp\.weixin\.qq\.com$/,['#js_article','#js_content','.rich_media_content']],
  ['xiaohongshu',/(^|\.)xiaohongshu\.com$/,['.note-detail-mask .note-container','.note-container','#noteContainer','.feeds-container','main']],
  ['qzone',/(^|\.)qzone\.qq\.com$/,['.qzone_feed','#feed_container','#QM_OwnerInfo_Icon','body']],
  ['mail',/(^|\.)(mail\.qq\.com|mail\.163\.com|mail\.126\.com|mail\.google\.com|outlook\.live\.com|outlook\.office\.com)$/,['#mailContentContainer','.mail_read_content','#mailContent','[role=main]','main','body']],
  ['x',/(^|\.)(x\.com|twitter\.com)$/,['[data-testid=primaryColumn]','main']],
  ['zhihu',/(^|\.)zhihu\.com$/,['.Post-Main','.Question-mainColumn','.SearchMain','main']],
 ];
 const profile=profiles.find(p=>p[1].test(host));
 let doc=document,root=null,selector='',frames=[];
 // QQ空间/QQ邮箱等页面常把正文放在同源 frame；跨域 frame 必须明确报告。
 for(const f of Array.from(document.querySelectorAll('iframe')).slice(0,30)){
  try{
   const child=f.contentDocument;
   if(!child){frames.push({url:f.src,accessible:false});continue;}
   frames.push({url:f.src,accessible:true});
   if(profile&&['mail','qzone'].includes(profile[0])){
    for(const s of profile[2].filter(s=>s!=='body')){
     const el=child.querySelector(s);if(el&&(el.innerText||'').trim()){doc=child;root=el;selector='iframe → '+s;break;}
    }
   }
  }catch(e){frames.push({url:f.src,accessible:false});}
 }
 if(!root)for(const s of (profile?profile[2]:['article','main','[role=main]'])){
  const el=doc.querySelector(s);if(el&&(el.innerText||'').trim()){root=el;selector=s;break;}
 }
 const items=Array.from((root||doc).querySelectorAll('article,.note-item,.feed-item,.List-item,[data-testid=tweet]')).slice(0,100)
  .map(el=>({text:(el.innerText||'').slice(0,5000),url:el.querySelector('a[href]')?.href||''}));
 return {root:root||doc.documentElement,site:profile?profile[0]:'generic',selector:selector||'document',frames,items};
})"""
