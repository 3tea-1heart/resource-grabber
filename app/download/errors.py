"""下载层的公共异常与常量。"""

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)


class DownloadCancelled(Exception):
    """任务被用户取消。"""
