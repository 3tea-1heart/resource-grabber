"""页面内录制脚本：captureStream + MediaRecorder，覆盖 blob / MSE 等无法直接下载的视频。"""

RECORD_JS = r"""
(() => {
  if (window.__RG_REC_CONTROL__) { return; }

  const state = {
    recorder: null,
    stream: null,
    element: null,
    chunks: [],
    bytes: 0,
    started: 0,
    stoppedAt: 0,
    mime: '',
    error: '',
    kind: 'video',
    pending: 0,
    chain: Promise.resolve()
  };

  const pick = () => {
    let best = null, bestScore = -1, bestKind = 'video';
    document.querySelectorAll('video, audio').forEach((el) => {
      const kind = el.tagName === 'AUDIO' ? 'audio' : 'video';
      const area = kind === 'video'
        ? ((el.videoWidth || 0) * (el.videoHeight || 0)
           || (el.clientWidth || 0) * (el.clientHeight || 0))
        : 1;
      const score = (!el.paused && !el.ended ? 1000000 : 0) + (el.readyState >= 2 ? 1000 : 0) + area;
      if (score > bestScore) { bestScore = score; best = el; bestKind = kind; }
    });
    return { el: best, kind: bestKind };
  };

  const toBase64 = (blob) => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const text = String(reader.result || '');
      // mimeType 里可能自带逗号（如 video/webm;codecs=vp9,opus），必须取最后一个逗号
      resolve(text.slice(text.lastIndexOf(',') + 1));
    };
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });

  const start = (options) => {
    const opts = options || {};
    if (state.recorder && state.recorder.state !== 'inactive') {
      return {ok: false, error: '已有录制正在进行'};
    }
    const all = Array.from(document.querySelectorAll('video, audio'));
    const selected = Number.isInteger(opts.index) ? all[opts.index] : null;
    const picked = selected ? {el: selected, kind: selected.tagName === 'AUDIO' ? 'audio' : 'video'} : pick();
    if (!picked.el) { return { ok: false, error: '页面里没有找到正在播放的视频或音频' }; }
    const el = picked.el;
    const kind = picked.kind;
    if (kind === 'audio' && ['mp4', 'webm', 'mkv'].includes(opts.outputFormat)) {
      return {ok: false, error: '音频录制请选择原格式、MP3 或 M4A'};
    }
    if (!el.captureStream && !el.mozCaptureStream) {
      return { ok: false, error: '当前浏览器不支持媒体捕获，请换用 Chrome / Edge' };
    }

    const resumed = false;
    if (el.paused || el.ended) {
      return {ok: false, error: '请先在网页播放所选媒体，再开始录制'};
    }
    state.chunks = []; state.bytes = 0; state.pending = 0; state.chain = Promise.resolve();
    const fps = 0;
    let stream = null;
    try {
      stream = el.captureStream ? el.captureStream() : el.mozCaptureStream();
      if (kind === 'audio') {
        stream.getVideoTracks().forEach((track) => track.stop());
        stream = new MediaStream(stream.getAudioTracks());
      }
      if (!stream.getTracks().length) {
        return {ok: false, error: '媒体音视频轨尚未就绪，请稍后重试'};
      }
    } catch (e) {
      return { ok: false, error: '捕获失败：' + String((e && e.message) || e) };
    }

    const candidates = kind === 'audio'
      ? ['audio/webm;codecs=opus', 'audio/webm']
      : ['video/webm;codecs=vp9,opus', 'video/webm;codecs=vp8,opus', 'video/webm'];
    let mimeType = '';
    for (const candidate of candidates) {
      try { if (window.MediaRecorder && MediaRecorder.isTypeSupported(candidate)) { mimeType = candidate; break; } }
      catch (e) {}
    }
    if (!mimeType) { return { ok: false, error: '当前浏览器不支持 WebM 录制编码' }; }

    const bitrate = Number(opts.videoBitsPerSecond) || 0;
    const recorderOptions = { mimeType: mimeType };
    if (kind === 'video' && bitrate > 0) { recorderOptions.videoBitsPerSecond = bitrate; }

    let recorder = null;
    try {
      recorder = new MediaRecorder(stream, recorderOptions);
    } catch (e) {
      if (stream) { stream.getTracks().forEach((track) => track.stop()); }
      return { ok: false, error: '录制器创建失败：' + String((e && e.message) || e) };
    }

    recorder.ondataavailable = (event) => {
      const blob = event.data;
      if (!blob || !blob.size) { return; }
      // 串行转换，保证分片按录制顺序排队（WebM 首片必须最先写入）
      state.pending += 1;
      state.chain = state.chain
        .then(() => toBase64(blob))
        .then((data) => {
          if (state.chunks.reduce((sum, item) => sum + item.length, 0) + data.length > 64 * 1024 * 1024) {
            state.error = '录制缓存已满，请保持浏览器连接';
            try { recorder.stop(); } catch (e) {}
            return;
          }
          state.chunks.push(data);
          state.bytes += blob.size;
        })
        .catch((err) => { state.error = String(err); })
        .then(() => { state.pending -= 1; });
    };
    recorder.onstop = () => {
      try { stream.getTracks().forEach((track) => track.stop()); } catch (e) {}
      state.stoppedAt = Date.now();
    };
    recorder.onerror = (event) => { state.error = String((event && event.error) || '录制出错'); };

    try { recorder.start(1000); }
    catch (e) {
      stream.getTracks().forEach((track) => track.stop());
      return { ok: false, error: '录制启动失败：' + String((e && e.message) || e) };
    }

    state.recorder = recorder;
    state.stream = stream;
    state.element = el;
    state.mime = mimeType;
    state.kind = kind;
    state.started = Date.now();
    state.stoppedAt = 0;
    state.error = '';

    return {
      ok: true,
      kind: kind,
      mime: mimeType,
      fps: fps,
      resumed: resumed,
      width: el.videoWidth || 0,
      height: el.videoHeight || 0,
      title: document.title,
      url: location.href
    };
  };

  const stop = () => {
    try {
      if (state.recorder && state.recorder.state !== 'inactive') { state.recorder.stop(); }
    } catch (e) { state.error = String(e); }
    return { ok: true };
  };

  const pop = (limit, maxBytes) => {
    const cap = Math.max(0, Number(maxBytes) || 0);
    const out = [];
    let take = 0;
    while (state.chunks.length && out.length < (Number(limit) || 20)) {
      const next = state.chunks[0];
      const size = next.length * 0.75;
      if (out.length > 0 && cap > 0 && take + size > cap) { break; }
      state.chunks.shift();
      out.push(next);
      take += size;
    }
    const active = !!(state.recorder && state.recorder.state !== 'inactive');
    const end = state.stoppedAt || (active && state.started ? Date.now() : 0);
    return {
      chunks: out,
      bytes: state.bytes,
      elapsed: state.started && end ? (end - state.started) / 1000 : 0,
      active: active,
      recorder: state.recorder ? state.recorder.state : 'none',
      position: state.element ? Number(state.element.currentTime || 0) : 0,
      paused: state.element ? !!state.element.paused : true,
      error: state.error,
      pending: state.pending,
      kind: state.kind,
      mime: state.mime
    };
  };

  window.__RG_REC_CONTROL__ = { start, stop, pop };
})();
"""



