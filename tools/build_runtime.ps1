<#
.SYNOPSIS
组装用于完整发行包的 Windows x64 嵌入式 Python 运行时。
.DESCRIPTION
校验固定版本下载包的 SHA-256，安装固定版本二进制依赖，再检查关键模块能否导入。
构建机需有同一主次版本的 Python；运行时目标必须位于项目 .tools/python 下。
.PARAMETER PythonVersion
要下载的 Python 完整版本号，需与 PythonSha256 对应。
.PARAMETER PythonSha256
嵌入式 ZIP 的预期摘要，缓存文件与新下载文件都必须通过校验。
.PARAMETER Destination
运行时目标目录，默认为 .tools/python/<版本>；已有目录将被重新构建。
#>
[CmdletBinding()]
param(
    [string]$PythonVersion = "3.12.10",
    [string]$PythonSha256 = "4ACBED6DD1C744B0376E3B1CF57CE906F9DC9E95E68824584C8099A63025A3C3",
    [string]$Destination = ""
)

$ErrorActionPreference = "Stop"
$project = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$toolsRoot = [System.IO.Path]::GetFullPath((Join-Path $project ".tools"))
$pythonRoot = [System.IO.Path]::GetFullPath((Join-Path $toolsRoot "python"))
if (-not $Destination) {
    $Destination = Join-Path $pythonRoot $PythonVersion
}
$runtimeRoot = [System.IO.Path]::GetFullPath($Destination)
# 先规范化绝对路径并检查目录边界，防止重建时清理到其他位置。
if (-not $runtimeRoot.StartsWith(
        $pythonRoot + [System.IO.Path]::DirectorySeparatorChar,
        [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "运行时目录必须位于 $pythonRoot 内: $runtimeRoot"
}

$requirements = Join-Path $project "requirements-runtime.txt"
if (-not (Test-Path -LiteralPath $requirements -PathType Leaf)) {
    throw "缺少固定版本依赖文件: $requirements"
}

$buildPython = (Get-Command python -ErrorAction Stop).Source
# 依赖由构建机 pip 安装到目标目录，主次版本一致才能使用匹配的二进制轮子。
$buildVersion = & $buildPython -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
$expectedSeries = ($PythonVersion -split '\.')[0..1] -join '.'
if ($buildVersion.Trim() -ne $expectedSeries) {
    throw "构建机 Python 必须是 $expectedSeries，当前为 $buildVersion"
}

$cacheRoot = Join-Path $toolsRoot "download-cache"
New-Item -ItemType Directory -Path $cacheRoot, $pythonRoot -Force | Out-Null
$archiveName = "python-$PythonVersion-embed-amd64.zip"
$archive = Join-Path $cacheRoot $archiveName
$download = "$archive.download"
$downloadUrl = "https://www.python.org/ftp/python/$PythonVersion/$archiveName"

# .download 后缀隔离未完成下载，只有摘要匹配后才升级为可复用缓存。
if (Test-Path -LiteralPath $archive -PathType Leaf) {
    $cachedHash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
    if ($cachedHash -ne $PythonSha256) {
        Write-Host "Discarding incomplete or invalid cached archive."
        Remove-Item -LiteralPath $archive -Force
    }
}
if (-not (Test-Path -LiteralPath $archive -PathType Leaf)) {
    Write-Host "Downloading $downloadUrl"
    Remove-Item -LiteralPath $download -Force -ErrorAction SilentlyContinue
    Invoke-WebRequest -Uri $downloadUrl -OutFile $download
    $downloadHash = (Get-FileHash -LiteralPath $download -Algorithm SHA256).Hash
    if ($downloadHash -ne $PythonSha256) {
        Remove-Item -LiteralPath $download -Force
        throw "下载的 Python 嵌入包 SHA-256 不匹配。预期 $PythonSha256，实际 $downloadHash"
    }
    Move-Item -LiteralPath $download -Destination $archive -Force
}
$actualHash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
if ($actualHash -ne $PythonSha256) {
    throw "Python 嵌入包 SHA-256 不匹配。预期 $PythonSha256，实际 $actualHash"
}

if (Test-Path -LiteralPath $runtimeRoot) {
    $resolvedRuntime = [System.IO.Path]::GetFullPath($runtimeRoot)
    if (-not $resolvedRuntime.StartsWith(
            $pythonRoot + [System.IO.Path]::DirectorySeparatorChar,
            [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "拒绝清理 Python 运行时目录以外的路径: $resolvedRuntime"
    }
    Remove-Item -LiteralPath $resolvedRuntime -Recurse -Force
}
New-Item -ItemType Directory -Path $runtimeRoot -Force | Out-Null
Expand-Archive -LiteralPath $archive -DestinationPath $runtimeRoot -Force

# 嵌入式 Python 默认隔离搜索路径；显式加入依赖目录并启用 sitecustomize。
$pth = Get-ChildItem -LiteralPath $runtimeRoot -Filter "python*._pth" |
    Select-Object -First 1
if (-not $pth) {
    throw "嵌入式 Python 中没有找到 ._pth 文件"
}
# 先剔除旧 _pth 里已有的路径与 site 行（含注释形式），再统一追加，避免重复。
$pthLines = Get-Content -LiteralPath $pth.FullName |
    Where-Object { $_ -notin @("#import site", "# import site", "import site", ".", "Lib", "Lib\site-packages") }
$pthLines += "."
$pthLines += "Lib"
$pthLines += "Lib\site-packages"
$pthLines += "import site"
Set-Content -LiteralPath $pth.FullName -Value $pthLines -Encoding ASCII

# 只接受预编译二进制包，避免在发布构建中引入额外的本地编译工具链。
$sitePackages = Join-Path $runtimeRoot "Lib\site-packages"
New-Item -ItemType Directory -Path $sitePackages -Force | Out-Null
& $buildPython -m pip install `
    --disable-pip-version-check `
    --only-binary=:all: `
    --upgrade `
    --target $sitePackages `
    -r $requirements
if ($LASTEXITCODE -ne 0) {
    throw "安装嵌入式运行时依赖失败，退出码 $LASTEXITCODE"
}

$siteCustomizeSource = Join-Path $project "tools\runtime_sitecustomize.py"
Copy-Item -LiteralPath $siteCustomizeSource `
    -Destination (Join-Path $sitePackages "sitecustomize.py") -Force

# 使用刚组装的解释器验证，而非构建机的解释器，才能发现打包时遗漏的依赖。
$runtimePython = Join-Path $runtimeRoot "python.exe"
& $runtimePython -c "import fastapi, matplotlib, numpy, scipy, uvicorn, windows_capture, cv2; from PySide6 import QtCore, QtGui, QtQuick, QtQml, QtQuickControls2, QtMultimedia; print('runtime imports ok')"
if ($LASTEXITCODE -ne 0) {
    throw "嵌入式 Python 导入验证失败，退出码 $LASTEXITCODE"
}

Write-Host "Embedded Python runtime: $runtimeRoot"
