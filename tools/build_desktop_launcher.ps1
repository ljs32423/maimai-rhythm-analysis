<#
.SYNOPSIS
用 Windows 自带的 .NET Framework 编译桌面启动器。默认放在项目根目录。
#>
[CmdletBinding()]
param([string]$OutputDirectory = "")

$ErrorActionPreference = "Stop"
$project = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
if (-not $OutputDirectory) {
    $OutputDirectory = $project
}
$output = Join-Path $OutputDirectory "节奏分析桌面版.exe"
$compiler = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) {
    throw "缺少 .NET Framework 4.x 编译器 $compiler"
}
$options = @(
    "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/codepage:65001",
    "/reference:System.Windows.Forms.dll", "/out:$output"
)
$icon = Join-Path $project "maimai-rhythm-analysis.ico"
if (Test-Path -LiteralPath $icon -PathType Leaf) {
    $options += "/win32icon:$icon"
}
& $compiler @options (Join-Path $PSScriptRoot "src\desktop_launcher\Program.cs")
if ($LASTEXITCODE -ne 0) {
    throw "桌面启动器编译失败，退出码 $LASTEXITCODE"
}
Write-Host "Desktop launcher: $output"
