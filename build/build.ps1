# 打包为 Windows 可执行程序（onedir 模式，避免 onefile 的启动慢与误报）
# 用法：powershell -ExecutionPolicy Bypass -File build\build.ps1
param([string]$DistRoot="",[string]$WorkRoot="")

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
if (!$DistRoot) { $DistRoot=Join-Path $root "dist" }
if (!$WorkRoot) { $WorkRoot=Join-Path $root "build\pyinstaller" }
$DistRoot=[System.IO.Path]::GetFullPath($DistRoot)
$WorkRoot=[System.IO.Path]::GetFullPath($WorkRoot)
$workspacePrefix=[System.IO.Path]::GetFullPath($root)+[System.IO.Path]::DirectorySeparatorChar
if (!$DistRoot.StartsWith($workspacePrefix,[System.StringComparison]::OrdinalIgnoreCase) -or !$WorkRoot.StartsWith($workspacePrefix,[System.StringComparison]::OrdinalIgnoreCase)) { throw "构建输出和清理目录必须位于项目工作区内" }

$buildUv=(Get-Command uv -ErrorAction Stop).Source
$pythonBase=(& $buildUv run --no-sync python -c "import sys; print(sys.base_prefix)").Trim()
$originalBuildPath=$env:PATH
# 只让依赖扫描看到当前Python和Windows运行库，避免开发工具的Poppler ICU覆盖系统ICU。
$env:PATH=(@((Join-Path $root '.venv\Scripts'),(Split-Path -Parent $buildUv),$pythonBase,(Join-Path $pythonBase 'Scripts'),$env:SystemRoot,(Join-Path $env:SystemRoot 'System32'),(Join-Path $env:SystemRoot 'System32\Wbem'),(Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0')) -join ';')
try {
& $buildUv run --no-sync pyinstaller `
    run.py `
    --name "ResourceGrabber" `
    --windowed `
    --onedir `
    --noconfirm `
    --clean `
    --collect-all yt_dlp `
    --collect-all imageio_ffmpeg `
    --collect-data trafilatura `
    --add-data "$root\browser-extension;browser-extension" `
    --exclude-module PySide6.QtWebEngineCore `
    --exclude-module PySide6.QtWebEngineWidgets `
    --exclude-module PySide6.QtWebEngineQuick `
    --exclude-module PySide6.QtQuick `
    --exclude-module PySide6.QtQml `
    --exclude-module PySide6.Qt3DCore `
    --exclude-module PySide6.Qt3DRender `
    --specpath "$root\build\spec" `
    --distpath "$DistRoot" `
    --workpath "$WorkRoot"
$buildExitCode=$LASTEXITCODE
} finally { $env:PATH=$originalBuildPath }

if ($buildExitCode -ne 0) { throw "PyInstaller 构建失败，退出码：$buildExitCode" }
$builtExe = Join-Path $DistRoot "ResourceGrabber\ResourceGrabber.exe"
if (!(Test-Path -LiteralPath $builtExe)) { throw "构建未生成可执行文件" }
Write-Host ""
Write-Host "完成：$builtExe"

# 构建中间目录里的同名 exe 缺少 _internal，误双击会报 “Failed to load Python DLL”，直接删掉
$intermediate = Join-Path $WorkRoot "ResourceGrabber\ResourceGrabber.exe"
if (Test-Path $intermediate) {
    Remove-Item $intermediate -Force
}
