<#
.SYNOPSIS
将 build_release.ps1 生成的完整 ZIP 封装为一个可独立分发的 Windows x64 EXE。
.EXAMPLE
pwsh -File tools/build_single_exe.ps1 -Version v0.6.0
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidatePattern('^v\d+\.\d+\.\d+$')]
    [string]$Version,
    [string]$OutputDirectory = (Join-Path $PSScriptRoot "..\release")
)

$ErrorActionPreference = "Stop"
$release = (Resolve-Path -LiteralPath $OutputDirectory).Path
$name = "maimai-rhythm-analysis-$Version-windows-x64-full"
$archive = Join-Path $release "$name.zip"
$compiler = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$output = Join-Path $release "节奏分析.exe"
if (-not (Test-Path -LiteralPath $archive -PathType Leaf) -or
    -not (Test-Path -LiteralPath "$archive.sha256" -PathType Leaf)) {
    throw "请先用 tools/build_release.ps1 -Version $Version 生成完整包和校验文件。"
}
$hash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
if ($hash -ne ((Get-Content -LiteralPath "$archive.sha256" -Raw) -split '\s+')[0]) {
    throw "完整包的 SHA-256 校验失败。"
}

# 编译器直接嵌入原始 ZIP。只把版本、包内前缀和校验值写进启动器。
$stage = Join-Path $release (".single-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    $metadata = Join-Path $stage "Build.cs"
    $binary = Join-Path $stage "节奏分析.exe"
    $log = Join-Path $stage "smoke.log"
    @"
using System.Reflection;
[assembly: AssemblyProduct("Maimai Rhythm Analysis")]
[assembly: AssemblyTitle("节奏分析")]
[assembly: AssemblyFileVersion("$($Version.Substring(1)).0")]
internal static class Build {
    public const string Prefix = "$name/";
    public const string Hash = "$hash";
}
"@ | Set-Content -LiteralPath $metadata -Encoding utf8
    $options = @(
        "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/codepage:65001",
        "/reference:System.IO.Compression.dll", "/reference:System.Drawing.dll",
        "/reference:System.Windows.Forms.dll", "/resource:$archive,package.zip",
        "/win32icon:$(Join-Path $PSScriptRoot '..\maimai-rhythm-analysis.ico')",
        "/out:$binary", $metadata, (Join-Path $PSScriptRoot "src\desktop_launcher\SingleFile.cs")
    )
    & $compiler @options
    if ($LASTEXITCODE -ne 0) {
        throw "单文件程序编译失败，退出码 $LASTEXITCODE"
    }
    # 使用临时配置，避免在构建机器上把曲库位置初始化为暂存目录。
    $previousConfig = $env:MRA_CONFIG
    try {
        $env:MRA_CONFIG = Join-Path $stage "config.json"
        $process = Start-Process -FilePath $binary -ArgumentList "--smoke-test" `
            -WorkingDirectory $stage -WindowStyle Hidden -RedirectStandardError $log -Wait -PassThru
        if ($process.ExitCode -ne 0) {
            throw "单文件启动检查失败 ($($process.ExitCode))`n$(Get-Content -LiteralPath $log -Raw)"
        }
    }
    finally {
        $env:MRA_CONFIG = $previousConfig
    }
    Move-Item -LiteralPath $binary -Destination $output -Force
    Write-Host "Single-file desktop smoke test: ok"
    Write-Host "Windows x64 EXE: $output"
}
finally {
    Remove-Item -LiteralPath $metadata, $binary, $log -Force -ErrorAction SilentlyContinue
    [IO.Directory]::Delete($stage)
}
