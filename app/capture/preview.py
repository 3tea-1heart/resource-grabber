"""有限大小的图片预览，不写入素材目录。"""
from __future__ import annotations
import io
import threading
import httpx
from PIL import Image, ImageOps
from ..download.errors import DownloadCancelled, UA

def fetch_image_preview(url: str, headers=None, cancel: threading.Event | None = None) -> dict:
    if not url.startswith(("http://", "https://")):
        raise ValueError("此地址暂不支持图片预览")
    limit = 8 * 1024 * 1024
    data = bytearray()
    with httpx.Client(follow_redirects=True, timeout=8) as client:
        with client.stream("GET", url, headers={"User-Agent": UA, **(headers or {})}) as response:
            response.raise_for_status()
            try:
                length = int(response.headers.get("content-length",0))
            except ValueError:
                length = 0
            if length > limit:
                raise ValueError("原图超过 8 MB，预览已跳过；仍可正常下载")
            for chunk in response.iter_bytes(65536):
                if cancel is not None and cancel.is_set():
                    raise DownloadCancelled()
                data.extend(chunk)
                if len(data) > limit:
                    raise ValueError("原图超过 8 MB，预览已跳过；仍可正常下载")
    with Image.open(io.BytesIO(data)) as image:
        width, height = image.size
        if width * height > 30_000_000:
            raise ValueError("原图像素过大，预览已跳过；仍可正常下载")
        image = ImageOps.exif_transpose(image)
        width, height = image.size
        image.thumbnail((480, 320))
        out = io.BytesIO()
        image.convert("RGBA").save(out, "PNG")
        return {"data": out.getvalue(), "width": width, "height": height}
