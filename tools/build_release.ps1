<#
.SYNOPSIS
将应用源码及所需工具打包为可直接运行的 Windows x64 ZIP。
.DESCRIPTION
先在暂存目录组装 app 与 required-programs，通过嵌入式 Python 冒烟检查后压缩，
并生成 SHA-256 校验文件；源码中的用户歌曲和下载缓存不纳入发行包。
.PARAMETER Version
用于包名和 VERSION 文件的版本号，格式为 v主版本.次版本.修订号。
.PARAMETER OutputDirectory
发行文件输出目录，默认为项目根目录下的 release。
.PARAMETER SkipRuntimeBuild
要求本地已有 Python 和 MajdataViewX，不下载运行时。
#>
[CmdletBinding()]
param(
    [string]$Version = "v0.3.0",
    [string]$OutputDirectory = "",
    [switch]$SkipRuntimeBuild
)

$ErrorActionPreference = "Stop"

if ($Version -notmatch '^v\d+\.\d+\.\d+$') {
    throw "Version 必须使用 v主版本.次版本.修订号 格式，例如 v0.2.0"
}

$project = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $OutputDirectory) {
    $OutputDirectory = Join-Path $project "release"
}
$releaseRoot = [System.IO.Path]::GetFullPath($OutputDirectory)
$packageName = "maimai-rhythm-analysis-$Version-windows-x64-full"
# 源码与较大的工具分开存放；启动器通过 MRA_APP_ROOT 连接二者。
$stageRoot = Join-Path $releaseRoot ".staging"
$packageRoot = Join-Path $stageRoot $packageName
$appRoot = Join-Path $packageRoot "app"
$runtimeRoot = Join-Path $packageRoot "required-programs\.tools"
$pythonVersion = "3.12.10"
$pythonSource = Join-Path $project ".tools\python\$pythonVersion"
$archive = Join-Path $releaseRoot "$packageName.zip"
$checksum = "$archive.sha256"

# 复制目录内容而非目录自身，保证发布布局不额外嵌套一层源目录名称。
function Copy-DirectoryContent([string]$Source, [string]$Destination) {
    if (-not (Test-Path -LiteralPath $Source -PathType Container)) {
        throw "缺少发行内容: $Source"
    }
    New-Item -ItemType Directory -Path $Destination -Force | Out-Null
    Get-ChildItem -LiteralPath $Source -Force | Copy-Item -Destination $Destination -Recurse -Force
}

# 相对 .tools 的结构在发布包中保持一致，供运行时按固定路径定位工具。
function Copy-Runtime([string]$RelativePath) {
    $source = Join-Path (Join-Path $project ".tools") $RelativePath
    $destination = Join-Path $runtimeRoot $RelativePath
    Copy-DirectoryContent $source $destination
}

New-Item -ItemType Directory -Path $releaseRoot -Force | Out-Null
# 旧版运行时也有 python.exe，打包前检查桌面预览与视频导出所需的组件。
$qtMultimedia = Join-Path $pythonSource "Lib\site-packages\PySide6\QtMultimedia.pyd"
$windowCapture = Join-Path $pythonSource "Lib\site-packages\windows_capture\windows_capture.pyd"
$opencv = Join-Path $pythonSource "Lib\site-packages\cv2\__init__.py"
if (-not (Test-Path -LiteralPath (Join-Path $pythonSource "python.exe") -PathType Leaf) -or
        -not (Test-Path -LiteralPath $windowCapture -PathType Leaf) -or
        -not (Test-Path -LiteralPath $opencv -PathType Leaf) -or
        -not (Test-Path -LiteralPath $qtMultimedia -PathType Leaf)) {
    if ($SkipRuntimeBuild) {
        throw "嵌入式 Python 缺少桌面预览或视频导出组件 $pythonSource"
    }
    & (Join-Path $PSScriptRoot "build_runtime.ps1") -PythonVersion $pythonVersion
    if ($LASTEXITCODE -ne 0) {
        throw "构建嵌入式 Python 运行时失败，退出码 $LASTEXITCODE"
    }
}
# 离屏启动检查不绘制着色器，使用随包的 Qt 额外检查预编译文件。
& (Join-Path $pythonSource "python.exe") -X utf8 (Join-Path $PSScriptRoot "build_shaders.py") --check
if ($LASTEXITCODE -ne 0) {
    throw "桌面着色器检查失败。请用 requirements-runtime.txt 指定的 PySide6 运行 python tools/build_shaders.py。"
}
if (Test-Path -LiteralPath $stageRoot) {
    # 暂存目录可重复构建，但递归清理前必须确认它仍位于本次发行目录内。
    $resolvedStage = [System.IO.Path]::GetFullPath($stageRoot)
    if (-not $resolvedStage.StartsWith($releaseRoot + [System.IO.Path]::DirectorySeparatorChar,
            [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "拒绝清理发行目录以外的路径: $resolvedStage"
    }
    Remove-Item -LiteralPath $resolvedStage -Recurse -Force
}
Remove-Item -LiteralPath $archive, $checksum -Force -ErrorAction SilentlyContinue

New-Item -ItemType Directory -Path $appRoot, $runtimeRoot, (Join-Path $appRoot "songs") -Force | Out-Null

Copy-DirectoryContent (Join-Path $project "mra") (Join-Path $appRoot "mra")
# 面向用户的说明由下方的 README 提供，开发文档留在仓库。
& (Join-Path $PSScriptRoot "build_desktop_launcher.ps1") -OutputDirectory $appRoot
$icon = Join-Path $project "maimai-rhythm-analysis.ico"
if (Test-Path -LiteralPath $icon -PathType Leaf) {
    Copy-Item -LiteralPath $icon -Destination $appRoot -Force
}

$rootFiles = @(
    "README.md",
    "THIRD_PARTY_NOTICES.md",
    "requirements.txt",
    "requirements-runtime.txt",
    "config.example.json",
    "web_app.py"
)
foreach ($file in $rootFiles) {
    Copy-Item -LiteralPath (Join-Path $project $file) -Destination $appRoot -Force
}

# 使用与源码版相同的播放器组件清单，避免携带独立编辑器和开发机缓存。
$viewerArgs = @("--stage", $runtimeRoot)
if ($SkipRuntimeBuild) {
    $viewerArgs += "--offline"
}
& (Join-Path $pythonSource "python.exe") -X utf8 (Join-Path $project "mra\majdata_runtime.py") @viewerArgs
if ($LASTEXITCODE -ne 0) {
    throw "组装 MajdataViewX 失败，退出码 $LASTEXITCODE"
}
Copy-Runtime "ffprobe\6.1.1"
Copy-Runtime "majdata_bridge"
Copy-Runtime "python\$pythonVersion"

# Qt 加载嵌套控件插件时仍受 Windows 路径长度限制，将发布包内的 QML 模块放到较浅的目录。
$packagePrefix = (Resolve-Path -LiteralPath $packageRoot).Path + [IO.Path]::DirectorySeparatorChar
$qmlSource = (Resolve-Path -LiteralPath (Join-Path $runtimeRoot "python\$pythonVersion\Lib\site-packages\PySide6\qml")).Path
$qmlTarget = [IO.Path]::GetFullPath((Join-Path $packageRoot "required-programs\qml"))
if (-not $qmlSource.StartsWith($packagePrefix, [StringComparison]::OrdinalIgnoreCase) -or
    -not $qmlTarget.StartsWith($packagePrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw "QML 模块路径超出发行包暂存目录"
}
Move-Item -LiteralPath $qmlSource -Destination $qmlTarget

$requiredFiles = @(
    (Join-Path $runtimeRoot "ffprobe\6.1.1\ffprobe.exe"),
    (Join-Path $runtimeRoot "majdata_bridge\MajdataBridge.exe"),
    (Join-Path $runtimeRoot "python\$pythonVersion\python.exe")
)
foreach ($file in $requiredFiles) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
        throw "发行包缺少必要可执行文件: $file"
    }
}

# 使用单引号 here-string 保留批处理变量，直到用户运行启动器时再由 cmd 展开。
$runAll = @'
@echo off
setlocal
cd /d "%~dp0"
set "MRA_APP_ROOT=%~dp0"
"%~dp0..\required-programs\.tools\python\3.12.10\python.exe" -m mra.run_all %*
exit /b %errorlevel%
'@

$startWeb = @'
@echo off
setlocal
cd /d "%~dp0"
set "MRA_APP_ROOT=%~dp0"
"%~dp0..\required-programs\.tools\python\3.12.10\python.exe" -m mra.web_app
if errorlevel 1 (
    echo.
    echo Web application stopped with an error.
    pause
)
exit /b %errorlevel%
'@

$songsReadme = @'
把每首歌放在这个目录下的独立文件夹中。

每首歌至少需要 maidata.txt 和 track.mp3，bg.png、pv.mp4 为可选文件。
'@

# 批处理内容使用 ASCII 和 Windows 换行，中文曲库说明使用 UTF-8。
Set-Content -LiteralPath (Join-Path $appRoot "run_all.bat") -Value ($runAll -replace "\r*\n", "`r`n") -Encoding ASCII
Set-Content -LiteralPath (Join-Path $appRoot "启动节奏分析.cmd") -Value ($startWeb -replace "\r*\n", "`r`n") -Encoding ASCII
Set-Content -LiteralPath (Join-Path $appRoot "songs\把歌曲放到这里.txt") -Value $songsReadme -Encoding UTF8
Set-Content -LiteralPath (Join-Path $packageRoot "VERSION") -Value $Version -Encoding ASCII

# 压缩前检查组装目录，缺失运行依赖时提前失败，避免生成表面完整的 ZIP。
& (Join-Path $PSScriptRoot "smoke_test_release.ps1") -PackageRoot $packageRoot
if ($LASTEXITCODE -ne 0) {
    throw "发行包冒烟测试失败，退出码 $LASTEXITCODE"
}

# 使用 Windows 自带的 tar.exe 打包（-a 按扩展名自动选格式），无需引入额外压缩依赖。
$tar = Get-Command tar.exe -ErrorAction Stop
# 显式写入 ZIP 的 UTF-8 标志，避免系统解压器把中文入口名称按本地代码页解码。
# Qt Quick 桌面端无需随 PySide6 分发 Chromium 和网页引擎资源。
& $tar.Source -a -c -f $archive --options "zip:hdrcharset=UTF-8" `
    --exclude="__pycache__" --exclude="*WebEngine*" `
    --exclude="*webengine*" --exclude="*WebView*" --exclude="v8_context_snapshot*" `
    -C $stageRoot $packageName
if ($LASTEXITCODE -ne 0) {
    throw "创建 ZIP 失败，退出码: $LASTEXITCODE"
}

& (Join-Path $pythonSource "python.exe") -c "import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); z.getinfo(sys.argv[2] + '/app/节奏分析桌面版.exe'); z.close()" $archive $packageName
if ($LASTEXITCODE -ne 0) {
    throw "无法从 ZIP 读取桌面启动器，请检查文件名编码。"
}

$hash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
# 校验文件记录最终 ZIP 的摘要，供下载后核对；完成后清除本次暂存副本。
Set-Content -LiteralPath $checksum -Value "$hash *$([System.IO.Path]::GetFileName($archive))" -Encoding ASCII
Remove-Item -LiteralPath $stageRoot -Recurse -Force

$size = [math]::Round((Get-Item -LiteralPath $archive).Length / 1MB, 2)
Write-Host "Release package: $archive"
Write-Host "Size: $size MB"
Write-Host "SHA-256: $hash"
