<#
.SYNOPSIS
将 build_release.ps1 生成的完整 ZIP 封装为一个可独立分发的 Windows x64 EXE。
.EXAMPLE
pwsh -File tools/build_single_exe.ps1 -Version v1.0.0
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
$name = "maimai-rhythm-analysis-$Version-windows-x64"
$archive = Join-Path $release "$name.zip"
$compiler = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$output = Join-Path $release "节奏分析.exe"
if (-not (Test-Path -LiteralPath $archive -PathType Leaf) -or
    -not (Test-Path -LiteralPath "$archive.sha256" -PathType Leaf)) {
    throw "请先用 tools/build_release.ps1 -Version $Version 生成 ZIP 和校验文件。"
}
$hash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
if ($hash -ne ((Get-Content -LiteralPath "$archive.sha256" -Raw) -split '\s+')[0]) {
    throw "ZIP 的 SHA-256 校验失败。"
}

# 运行组件不随应用版本、压缩顺序、时间戳变化。使用相对文件名和解压后的内容计算标识。
$zip = [IO.Compression.ZipFile]::OpenRead($archive)
try {
    $entries = [Collections.Generic.SortedDictionary[string,string]]::new([StringComparer]::Ordinal)
    $prefix = "$name/required-programs/"
    foreach ($entry in $zip.Entries) {
        if (!$entry.Name -or !$entry.FullName.StartsWith($prefix, [StringComparison]::Ordinal)) { continue }
        $inputStream = $entry.Open()
        try {
            $digest = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($inputStream))
            $entries.Add($entry.FullName.Substring($prefix.Length), $digest)
        } finally { $inputStream.Dispose() }
    }
    if (!$entries.Count) { throw "未找到运行组件。" }
    $identity = [Text.StringBuilder]::new()
    foreach ($entry in $entries.GetEnumerator()) {
        [void]$identity.Append($entry.Value).Append(' ').Append($entry.Key).Append("`n")
    }
    $bytes = [Text.Encoding]::UTF8.GetBytes($identity.ToString())
    $runtimeHash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes)).ToLowerInvariant()
} finally { $zip.Dispose() }

# 编译器仍直接嵌入原始 ZIP。
$stage = Join-Path $release (".s-" + [Guid]::NewGuid().ToString("N").Substring(0, 12))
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
    public const string RuntimeHash = "$runtimeHash";
}
"@ | Set-Content -LiteralPath $metadata -Encoding utf8
    $options = @(
        "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/codepage:65001",
        "/reference:System.IO.Compression.dll", "/reference:System.Drawing.dll",
        "/reference:System.Windows.Forms.dll", "/resource:$archive,package.zip",
        "/win32icon:$(Join-Path $PSScriptRoot '..\maimai-rhythm-analysis.ico')",
        "/out:$binary", $metadata, (Join-Path $PSScriptRoot "src\desktop_launcher\SingleFile.cs"),
        (Join-Path $PSScriptRoot "src\desktop_launcher\Cache.cs")
    )
    & $compiler @options
    if ($LASTEXITCODE -ne 0) {
        throw "单文件程序编译失败，退出码 $LASTEXITCODE"
    }
    # 使用临时配置，避免在构建机器上把曲库位置初始化为暂存目录。
    $previousConfig = $env:MRA_CONFIG
    $previousCache = $env:MRA_CACHE_DIR
    $previousProfile = $env:MRA_PROFILE_DIR
    try {
        $env:MRA_CONFIG = Join-Path $stage "config.json"
        $env:MRA_CACHE_DIR = Join-Path $stage "r"
        $env:MRA_PROFILE_DIR = Join-Path $stage "profiles"
        $process = Start-Process -FilePath $binary -ArgumentList "--smoke-test" `
            -WorkingDirectory $stage -WindowStyle Hidden -RedirectStandardError $log -Wait -PassThru
        if ($process.ExitCode -ne 0) {
            throw "单文件启动检查失败 ($($process.ExitCode))`n$(Get-Content -LiteralPath $log -Raw)"
        }
    }
    finally {
        $env:MRA_CONFIG = $previousConfig
        $env:MRA_CACHE_DIR = $previousCache
        $env:MRA_PROFILE_DIR = $previousProfile
    }
    Move-Item -LiteralPath $binary -Destination $output -Force
    Write-Host "Single-file desktop smoke test: ok"
    Write-Host "Windows x64 EXE: $output"
}
finally {
    $resolvedStage = (Resolve-Path -LiteralPath $stage).Path
    if ([IO.Path]::GetDirectoryName($resolvedStage) -ne $release -or
        [IO.Path]::GetFileName($resolvedStage) -notmatch '^\.s-[0-9a-f]{12}$' -or
        (Get-Item -LiteralPath $resolvedStage -Force).LinkType) {
        throw "拒绝清理非本次构建目录 $resolvedStage"
    }
    Remove-Item -LiteralPath $resolvedStage -Force -Recurse
}
