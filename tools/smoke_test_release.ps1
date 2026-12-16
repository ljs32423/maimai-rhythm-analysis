<#
.SYNOPSIS
检查已组装发行目录中的嵌入式 Python、Web 应用工厂、桌面启动器及 QML。
.PARAMETER PackageRoot
同时包含 app 和 required-programs 的发行包根目录；此检查不启动 HTTP 服务。
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$PackageRoot
)

$ErrorActionPreference = "Stop"
$package = (Resolve-Path -LiteralPath $PackageRoot).Path
$appRoot = Join-Path $package "app"
# 版本号必须与 build_runtime.ps1 / build_release.ps1 的默认 3.12.10 保持一致。
$python = Join-Path $package "required-programs\.tools\python\3.12.10\python.exe"
$desktop = Join-Path $appRoot "节奏分析桌面版.exe"

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Embedded Python not found: $python"
}
if (-not (Test-Path -LiteralPath (Join-Path $appRoot "mra\web_app.py") -PathType Leaf)) {
    throw "Packaged web application not found under: $appRoot"
}
if (-not (Test-Path -LiteralPath $desktop -PathType Leaf)) {
    throw "Desktop launcher not found: $desktop"
}
# 离屏启动测试不加载 Windows 窗口、歌曲解码和投稿封面编码插件。
$plugins = Join-Path (Split-Path -Parent $python) "Lib\site-packages\PySide6\plugins"
foreach ($plugin in @("platforms\qwindows.dll", "multimedia\ffmpegmediaplugin.dll", "imageformats\qjpeg.dll")) {
    if (-not (Test-Path -LiteralPath (Join-Path $plugins $plugin) -PathType Leaf)) {
        throw "Qt plugin missing from runtime: $plugin"
    }
}

$previousAppRoot = $env:MRA_APP_ROOT
# 临时指定被测包的应用目录，确保导入的是发行代码而不是构建工作区的副本。
try {
    $env:MRA_APP_ROOT = $appRoot
    & $python -c "from mra.majdata_runtime import ROOT, VIEWER, require_viewer; home=require_viewer(); assert home == ROOT.parent/'required-programs'/'.tools'/VIEWER; assert not (home/'MajdataEdit-Neo.exe').exists(); print('MajdataViewX smoke test: ok')"
    if ($LASTEXITCODE -ne 0) {
        throw "Bundled MajdataViewX check failed with exit code $LASTEXITCODE"
    }
    & $python -c "import cv2; from mra.movie_render import disc_frames; assert cv2.videoio_registry.hasBackend(cv2.CAP_FFMPEG); print('movie decoder smoke test: ok')"
    if ($LASTEXITCODE -ne 0) {
        throw "Bundled movie decoder check failed with exit code $LASTEXITCODE"
    }
    & $python -c "import os, fastapi, uvicorn, numpy, scipy, matplotlib, PIL; from mra.web_app import create_app; app=create_app(songs_root=os.path.join(os.environ['MRA_APP_ROOT'], 'songs')); assert app.title == 'Maimai Rhythm Analysis'; print('web smoke test: ok')"
    if ($LASTEXITCODE -ne 0) {
        throw "Embedded Python import smoke test failed with exit code $LASTEXITCODE"
    }
}
finally {
    # 无论导入是否成功，都恢复调用者环境，避免影响后续构建命令。
    $env:MRA_APP_ROOT = $previousAppRoot
}

# 从实际的桌面启动器加载离屏窗口，覆盖配套 Python 定位和 QML 插件加载。
$log = [System.IO.Path]::GetTempFileName()
try {
    $process = Start-Process -FilePath $desktop -ArgumentList "--smoke-test" `
        -WindowStyle Hidden -RedirectStandardError $log -Wait -PassThru
    if ($process.ExitCode -ne 0) {
        throw "Desktop smoke test failed ($($process.ExitCode))`n$(Get-Content -LiteralPath $log -Raw)"
    }
    Write-Host "Desktop smoke test: ok"
}
finally {
    Remove-Item -LiteralPath $log -Force -ErrorAction SilentlyContinue
}
