"""页面媒体录制：停止排空后转码；异常保留恢复文件。"""
from __future__ import annotations
import base64
import json
import time
from pathlib import Path
from ..download.ffmpeg_tools import ffmpeg_exe
from ..download.outputs import temporary_output, commit_output
from ..download.process import run_media
from ..media.processing import process_media, ProcessingOptions
from ..sniff.record_script import RECORD_JS

def _evaluate(session, sid, expression, timeout=20):
    value=session.evaluate(sid,expression,timeout=timeout)
    if isinstance(value,str):
        value=json.loads(value) if value else {}
    return value if isinstance(value,dict) else {}

def _remux(source, dest, kind, fps=0, end=0):
    try:
        return process_media(source,ProcessingOptions(end=end,format=dest.suffix.lstrip('.'),fps=fps),
                             kind=kind,dest=dest)
    except Exception as exc:
        raise RuntimeError(f'转码失败，原始录制保留在 {source}：{exc}') from exc

def record_page(session, session_id, dest: Path, fps=0, duration=0.0,
                progress=None, status=None, cancel=None, media_index=None, output_format="original"):
    ProcessingOptions(format=output_format,fps=fps)
    part=temporary_output(dest.with_suffix('.webm'))
    recorded=0
    _evaluate(session,session_id,RECORD_JS)
    started=_evaluate(session,session_id,'window.__RG_REC_CONTROL__.start('+json.dumps({'index':media_index,'outputFormat':output_format})+')')
    if not started.get('ok'):
        raise RuntimeError(started.get('error') or '页面录制启动失败')
    kind=started.get('kind','video')
    if output_format != 'original':
        if kind == 'audio' and output_format not in ('mp3','m4a'):
            _evaluate(session,session_id,'window.__RG_REC_CONTROL__.stop()')
            raise ValueError('音频录制请选择原格式、MP3 或 M4A')
        dest=dest.with_suffix('.'+output_format)
    elif kind == 'audio':
        dest=dest.with_suffix('.m4a')
    idle=0
    stop_at=None
    requested_end=None
    began=time.monotonic()
    try:
        with part.open('wb') as handle:
            while True:
                payload=_evaluate(session,session_id,'window.__RG_REC_CONTROL__.pop(10, 2097152)')
                for chunk in payload.get('chunks',[]):
                    data=base64.b64decode(chunk,validate=True)
                    handle.write(data)
                    recorded+=len(data)
                handle.flush()
                elapsed=float(payload.get('elapsed') or time.monotonic()-began)
                if payload.get('error'):
                    raise RuntimeError(payload['error'])
                wants_stop = (duration and elapsed >= duration) or (cancel is not None and cancel.is_set())
                if requested_end is None and wants_stop:
                    requested_end = min(elapsed,duration) if duration else max(0.1,elapsed)
                # 部分浏览器首次编码约需两秒；先排出有效帧，保存时再裁至用户时长。
                if stop_at is None and requested_end is not None and elapsed >= 2:
                    _evaluate(session,session_id,'window.__RG_REC_CONTROL__.stop()')
                    stop_at=time.monotonic()
                if stop_at and time.monotonic()-stop_at > 30:
                    raise RuntimeError('等待录制尾片超时')
                if not payload.get('active') and not payload.get('pending') and not payload.get('chunks'):
                    idle+=1
                    if idle >= 3:
                        break
                else:
                    idle=0
                if progress:
                    progress(recorded,0)
                if status:
                    status(f'录制中 {elapsed:.1f} 秒 · {recorded/1048576:.1f} MB')
                time.sleep(0.3)
    except Exception as exc:
        raise RuntimeError(f'录制中断：{exc}。已采集数据保留在 {part}') from exc
    finally:
        try:
            _evaluate(session,session_id,'window.__RG_REC_CONTROL__.stop()',timeout=3)
        except Exception:
            pass
    if not recorded:
        part.unlink(missing_ok=True)
        raise RuntimeError('没有录到内容，请先播放所选媒体')
    if status:
        status('录制结束，正在转码保存…')
    result=_remux(part,dest,kind,fps,requested_end or 0)
    part.unlink(missing_ok=True)
    if status:
        status('录制已保存')
    return result

