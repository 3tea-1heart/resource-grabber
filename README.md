# 素材捕捉器 · ResourceGrabber

把有权保存的网页图片、音视频和正文收进本地素材库。你可以在浏览器打开原网页，在桌面端预览、挑选，保存时一起记录来源，日后用标签和备注找回来。

[下载 Windows 便携版](https://github.com/3tea-1heart/resource-grabber/releases/tag/v2026.11.09.2) · [浏览器连接与故障排查](日常浏览器连接与故障修复.md)

## 第一次使用

1. 在 Windows 10/11 解压发行 ZIP，打开 `ResourceGrabber.exe`。旁边的 `_internal` 目录要一起保留。需要 Chrome、Edge 等 Chromium 浏览器；不支持 Firefox。
2. 可以手动安装并配对[浏览器扩展](browser-extension)，或选择独立工作区。首次建议在自己的网站或获准使用的样本上试一次。
3. 选中标签页，点击「开始捕捉」，或直接选择「抓取页面图片」「保存正文」。音视频可按来源选择原文件下载、页面解析或对获准使用的媒体录制。在任务页查看结果，或回素材库整理文件。

## 能做什么，哪里有限制？

- 批量筛选图片、将正文导出为 Markdown；按需用 FFmpeg 裁切和转换音视频。
- 素材库保留页面来源和文件位置，支持检索、标注和重新定位。可选的本机认证接口见[接口说明](agent.md)。
- 不支持 DRM，也不能授予访问权限。站点调整可能影响网页解析，休眠或跳转可能中断录制。只采集你有权保存和使用的内容。

## 开发与沿革

从网页捕捉和下载工具，逐步加入媒体处理、素材库和本机接口。2026.11.09.2 改进了日常浏览器连接；详见[优化实施记录](优化实施记录.md)。

源码运行需要 Python 3.11+ 和 uv：

```powershell
uv sync
uv run python run.py
```

[构建脚本](build/build.ps1) · [此前的详细说明](https://github.com/3tea-1heart/resource-grabber/blob/73243a11b29781a7698e8d960bb801ecab2383bc/README.md) · [MIT 许可](LICENSE)
