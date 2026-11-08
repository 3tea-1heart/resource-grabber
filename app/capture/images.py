"""批量图片：以实际解码尺寸复核，记录逐项结果。"""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
from urllib.parse import urlparse
from PIL import Image, ImageOps
from ..download.errors import DownloadCancelled
from ..download.http_dl import download_file, guess_extension
from ..download.outputs import temporary_output, commit_output
from ..utils import safe_filename

def _name_for(url, index):
    digest = hashlib.md5(url.encode()).hexdigest()[:8]
    return f"{index:03d}_{safe_filename(Path(urlparse(url).path).stem,40)}_{digest}"

def _convert(path, target, resize_width=0, resize_height=0):
    if target == 'original' and not (resize_width or resize_height):
        return path
    dest = path if target == 'original' else path.with_suffix('.'+target)
    temp = temporary_output(dest)
    try:
        with Image.open(path) as image:
            fmt = image.format
            if (resize_width or resize_height) and getattr(image, 'is_animated', False):
                raise ValueError('动图缩放暂不支持，原始下载已保留')
            image = ImageOps.exif_transpose(image)
            if resize_width or resize_height:
                image.thumbnail((resize_width or image.width, resize_height or image.height), Image.Resampling.LANCZOS)
            if target == 'jpg':
                image.convert('RGB').save(temp, 'JPEG', quality=92)
            elif target == 'original':
                image.save(temp, fmt)
            else:
                image.save(temp, {'png':'PNG','webp':'WEBP'}[target])
        output = commit_output(temp, dest)
        path.unlink(missing_ok=True)
        return output
    finally:
        temp.unlink(missing_ok=True)

def download_images(items, outdir, headers_for, min_width=0, min_height=0,
                    image_format='original', progress=None, cancel=None, resize_width=0, resize_height=0):
    outdir.mkdir(parents=True, exist_ok=True)
    results = []
    ok = 0
    try:
        for index,item in enumerate(items,1):
            if cancel is not None and cancel.is_set():
                raise DownloadCancelled()
            url = item.get('url','')
            row = {'url':url, 'status':'failed'}
            try:
                if not url:
                    raise ValueError('图片地址为空')
                dest = outdir / (_name_for(url,index)+guess_extension(url))
                dest = download_file(url,dest,headers_for(url),cancel=cancel)
                with Image.open(dest) as image:
                    width,height = image.size
                    actual_format = image.format
                row.update(width=width,height=height)
                if width < min_width or height < min_height:
                    dest.unlink(missing_ok=True)
                    row['status']='filtered'
                else:
                    if image_format == 'original' and dest.suffix == '.bin':
                        suffix = Image.registered_extensions()
                        ext = next((e for e,f in suffix.items() if f == actual_format),'.bin')
                        dest = commit_output(dest,dest.with_suffix(ext))
                    dest = _convert(dest,image_format,resize_width,resize_height)
                    with Image.open(dest) as output:
                        output_width,output_height = output.size
                    row.update(status='done',path=str(dest),output_width=output_width,output_height=output_height)
                    ok += 1
            except DownloadCancelled:
                raise
            except Exception as exc:
                row['error']=str(exc)
            results.append(row)
            if progress:
                progress(index,len(items))
    finally:
        report = temporary_output(outdir / '图片结果.json')
        report.write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')
        commit_output(report,outdir / '图片结果.json')
    if not ok:
        raise RuntimeError(f'没有成功保存图片（过滤或失败 {len(results)} 项），详见 {outdir / "图片结果.json"}')
    return ok,len(results)-ok
