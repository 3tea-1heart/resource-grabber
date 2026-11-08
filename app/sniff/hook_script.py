"""注入到页面的 Hook 脚本：暴露 fetch/XHR/MSE 里的隐藏资源。"""

HOOK_JS = r"""
(() => {
  if (window.__RG_HOOKED__) { return; }
  window.__RG_HOOKED__ = true;

  const items = new Map();

  const guess = (url, mime) => {
    const m = String(mime || '').toLowerCase();
    const u = String(url || '');
    if (m.indexOf('video/') === 0 || /\.(mp4|webm|mkv|mov|m3u8|mpd|flv|m4s)(\?|#|$)/i.test(u)) return 'video';
    if (m.indexOf('audio/') === 0 || /\.(mp3|m4a|aac|flac|wav|ogg|opus)(\?|#|$)/i.test(u)) return 'audio';
    return null;
  };

  const add = (url, kind, mime) => {
    const u = String(url || '');
    if (!u || u.indexOf('data:') === 0 || u.indexOf('javascript:') === 0) { return; }
    if (!items.has(u)) { items.set(u, { url: u, kind: kind || 'video', mime: mime || '' }); }
  };

  try {
    const originalFetch = window.fetch;
    if (originalFetch) {
      window.fetch = function () {
        try {
          const first = arguments[0];
          const u = typeof first === 'string' ? first : (first && first.url);
          const k = guess(u, '');
          if (k) { add(u, k, ''); }
        } catch (e) {}
        return originalFetch.apply(this, arguments);
      };
    }
  } catch (e) {}

  try {
    const originalOpen = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function (method, url) {
      try {
        const k = guess(url, '');
        if (k) { add(url, k, ''); }
      } catch (e) {}
      return originalOpen.apply(this, arguments);
    };
  } catch (e) {}

  try {
    if (window.MediaSource) {
      const originalAdd = MediaSource.prototype.addSourceBuffer;
      MediaSource.prototype.addSourceBuffer = function (mime) {
        try { add(location.href + '#mse', 'video', String(mime || '')); } catch (e) {}
        return originalAdd.call(this, mime);
      };
    }
  } catch (e) {}

  document.addEventListener('loadstart', (event) => {
    const target = event.target;
    if (!target || !target.tagName) { return; }
    if (target.tagName !== 'VIDEO' && target.tagName !== 'AUDIO') { return; }
    const u = target.currentSrc || target.src || '';
    if (!u) { return; }
    if (u.indexOf('blob:') === 0) { add(u, target.tagName === 'AUDIO' ? 'audio' : 'video', 'blob'); }
    else { const k = guess(u, ''); if (k) { add(u, k, ''); } }
  }, true);

  window.__RG_SNAPSHOT__ = () => {
    // 补扫注入前已加载的媒体与资源，不能只依赖未来的 loadstart。
    document.querySelectorAll('video,audio').forEach(el => {
      const url=el.currentSrc||el.src;
      if(url) add(url,el.tagName==='AUDIO'?'audio':'video',url.startsWith('blob:')?'blob':(el.tagName==='AUDIO'?'audio/mp4':'video/mp4'));
    });
    document.querySelectorAll('img').forEach(el=>{
      const url=el.currentSrc||el.src;
      if(url&&!url.startsWith('data:')){
        add(url,'image','image/unknown');
        Object.assign(items.get(url),{width:el.naturalWidth,height:el.naturalHeight,title:(el.alt||'').slice(0,80)});
      }
    });
    performance.getEntriesByType('resource').slice(-1500).forEach(e=>{
      const kind=guess(e.name,'');
      if(kind||/\.(m4s|cmfv|cmfa)(\?|$)/i.test(e.name))add(e.name,kind||'video','');
    });
    const play=window.__playinfo__?.data;
    for(const track of [...(play?.dash?.video||[]),...(play?.dash?.audio||[])]) {
      const url=track.baseUrl||track.base_url;
      if(url) {add(url,String(track.mimeType||track.mime_type||'').startsWith('audio')?'audio':'video',track.mimeType||track.mime_type||'');}
    }
    for(const clip of play?.durl||[])if(clip.url)add(clip.url,'video','video/mp4');
    return JSON.stringify(Array.from(items.values()));
  };

  window.__RG_SCAN_IMAGES__ = () => {
    const out = [];
    const seen = new Set();
    const push = (url, width, height) => {
      if (!url || url.indexOf('data:') === 0 || seen.has(url)) { return; }
      seen.add(url);
      out.push({ url: url, width: width || 0, height: height || 0 });
    };
    const largestSrcset = (srcset) => {
      let best = '', bestValue = -1;
      for (const part of String(srcset || '').split(',')) {
        const bits = part.trim().split(/\s+/);
        if (!bits[0]) { continue; }
        const value = parseFloat(bits[1] || '1') || 1;
        if (value > bestValue) { bestValue = value; best = bits[0]; }
      }
      return best;
    };
    document.querySelectorAll('img').forEach((img) => {
      const width = img.naturalWidth || img.width || 0;
      const height = img.naturalHeight || img.height || 0;
      const best = largestSrcset(img.getAttribute('srcset'));
      push(img.currentSrc || best || img.src, width, height);
    });
    document.querySelectorAll('picture source').forEach((source) => {
      const best = largestSrcset(source.getAttribute('srcset'));
      if (best) { push(best, 0, 0); }
    });
    document.querySelectorAll('video').forEach((video) => {
      if (video.poster) { push(video.poster, video.naturalWidth || 0, video.naturalHeight || 0); }
    });
    let scanned = 0;
    document.querySelectorAll('*').forEach((el) => {
      if (scanned++ > 4000) { return; }
      try {
        const bg = getComputedStyle(el).backgroundImage;
        if (!bg || bg === 'none' || bg.indexOf('url(') === -1) { return; }
        const match = bg.match(/url\(["']?(.*?)["']?\)/);
        if (match) { push(match[1], el.clientWidth || 0, el.clientHeight || 0); }
      } catch (e) {}
    });
    return out;
  };

  window.__RG_PAGE__ = () => JSON.stringify({
    title: document.title,
    url: location.href,
    html: document.documentElement.outerHTML
  });
})();
"""


