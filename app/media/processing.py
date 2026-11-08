"""下载后的音视频处理：准确裁切、容器/编码转换和输出帧率。"""
from __future__ import annotations
import json
import math
from dataclasses import dataclass, asdict
from pathlib import Path
from ..download.ffmpeg_tools import ffmpeg_exe
from ..download.outputs import temporary_output, commit_output
from ..download.process import run_media

AUDIO_SUFFIXES = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus"}

@dataclass(frozen=True)
class ProcessingOptions:
    start: float = 0.0
    end: float = 0.0
    format: str = "original"
    fps: int = 0

    def __post_init__(self):
        if any(not math.isfinite(n) or n < 0 for n in (self.start,self.end)):
            raise ValueError("时间必须是有限非负数")
        if self.end and self.end <= self.start:
            raise ValueError("终点必须晚于起点")
        if self.format not in {"original","mp4","webm","mkv","mp3","m4a"}:
            raise ValueError("不支持的输出格式")
        if self.fps not in {0,15,24,25,30,50,60}:
            raise ValueError("不支持的输出帧率")

    @property
    def needed(self):
        return bool(self.start or self.end or self.fps or self.format != "original")

def process_media(source: Path, options: ProcessingOptions, *, kind="", cancel=None,
                  status=None, dest: Path | None = None) -> Path:
    if not options.needed:
        return source
    from ..library.export import probe
    if options.start or options.end:
        duration = probe(source).get("duration",0)
        if duration > 0 and options.start >= duration:
            raise ValueError(f"裁切起点超出媒体时长（{duration:.2f} 秒），原始文件已保留")
    audio = kind == "audio" or source.suffix.lower() in AUDIO_SUFFIXES
    if audio and options.format == "original" and not (options.start or options.end):
        return source
    fmt = options.format
    if fmt == "original":
        fmt = source.suffix.lower().lstrip(".")
        if fmt not in {"mp4","webm","mkv","mp3","m4a"}:
            fmt = "m4a" if audio else "mp4"
    if audio and fmt in {"mp4","webm","mkv"}:
        raise ValueError("音频源请选择原格式、MP3 或 M4A 输出")
    dest = dest or source.with_name(f"{source.stem}_处理.{fmt}")
    temp = temporary_output(dest)
    command = [ffmpeg_exe(),"-hide_banner","-nostdin","-y","-loglevel","error","-i",str(source)]
    if options.start:
        command += ["-ss",str(options.start)]
    if options.end:
        command += ["-t",str(options.end-options.start)]
    if fmt in {"mp3","m4a"}:
        command += ["-vn","-c:a","libmp3lame" if fmt == "mp3" else "aac","-b:a","192k"]
    else:
        command += ["-map","0:v:0","-map","0:a:0?"]
        if fmt == "webm":
            command += ["-c:v","libvpx-vp9","-deadline","realtime","-cpu-used","6","-crf","32","-b:v","0","-c:a","libopus"]
        else:
            command += ["-c:v","libx264","-preset","veryfast","-crf","20","-c:a","aac"]
            # 奇数宽高不能直接编码为 yuv420p，补齐至偶数像素。
            command += ["-vf","pad=ceil(iw/2)*2:ceil(ih/2)*2","-pix_fmt","yuv420p"]
            if fmt == "mp4":
                command += ["-movflags","+faststart"]
        if options.fps:
            command += ["-r",str(options.fps)]
    command += [str(temp)]
    if status:
        status("正在裁切 / 转码，原始下载文件会保留…")
    try:
        run_media(command,cancel,timeout=21600)
        if not temp.exists() or not temp.stat().st_size:
            raise RuntimeError("处理后没有生成有效媒体")
        output_duration = probe(temp).get("duration",0)
        if output_duration <= 0:
            raise RuntimeError("处理结果没有可播放时长，原始文件已保留")
        result = commit_output(temp,dest)
        metadata = result.with_suffix(result.suffix+".处理信息.json")
        info_temp = temporary_output(metadata)
        try:
            info_temp.write_text(json.dumps({"source_file":str(source),"output_file":str(result),
                                            "processing":asdict(options),"output_duration":output_duration},ensure_ascii=False,indent=2),encoding="utf-8")
            commit_output(info_temp,metadata)
        finally:
            info_temp.unlink(missing_ok=True)
        if status:
            status(f"处理完成 · {output_duration:.2f} 秒 · {fmt.upper()}")
        return result
    finally:
        temp.unlink(missing_ok=True)
