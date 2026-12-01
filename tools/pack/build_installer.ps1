# 把 dist\HandLink 压成安装包（Inno Setup）
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\pack\build_installer.ps1
#   powershell ... -File tools\pack\build_installer.ps1 -Iscc "D:\path\ISCC.exe"
#
# 先跑 tools\pack\build_bundle.ps1 生成 dist\HandLink。
# 没装 Inno Setup 的话：winget install --id JRSoftware.InnoSetup.7 -e -s winget -i
# 产物：dist\HandLink-Setup-1.0.0.exe（约 100 MB）

param(
    [string] $Iscc = '',
    [switch] $SkipBundle
)

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$root = Split-Path -Parent (Split-Path -Parent $here)
Set-Location -LiteralPath $root

if (-not $SkipBundle) {
    $bundle = Join-Path $root 'dist\HandLink\HandLink.exe'
    if (-not (Test-Path -LiteralPath $bundle)) {
        throw "还没有 dist\HandLink，先跑 tools\pack\build_bundle.ps1"
    }
}

function Find-Iscc {
    param([string] $Hint)
    if ($Hint) {
        if (Test-Path -LiteralPath $Hint) { return $Hint }
        throw "指定的 ISCC 不存在：$Hint"
    }
    if ($env:ISCC -and (Test-Path -LiteralPath $env:ISCC)) { return $env:ISCC }
    $candidates = @(
        "$env:ProgramFiles\Inno Setup 7\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 7\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 7\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
    )
    foreach ($c in $candidates) {
        if (Test-Path -LiteralPath $c) { return $c }
    }
    $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw @'
没找到 ISCC.exe。装一个 Inno Setup（只需要装一次）：
  winget install --id JRSoftware.InnoSetup.7 -e -s winget -i
或者从 https://jrsoftware.org/isdl.php 下载安装，再用 -Iscc 指定路径。
'@
}

$iscc = Find-Iscc -Hint $Iscc
Write-Host "  ISCC : $iscc" -ForegroundColor Cyan
Write-Host '  正在编译安装包（LZMA2 最高压缩，3~6 分钟）...' -ForegroundColor Cyan

& $iscc /Qp (Join-Path $here 'HandLink.iss')
if ($LASTEXITCODE -ne 0) { throw "ISCC 失败（代码 $LASTEXITCODE）" }

$setup = Get-ChildItem -LiteralPath (Join-Path $root 'dist') -Filter 'HandLink-Setup-*.exe' |
         Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $setup) { throw '编译成功但没找到安装包' }
Write-Host ''
Write-Host ("  已生成 {0}（{1:N0} MB）" -f $setup.FullName, ($setup.Length / 1MB)) -ForegroundColor Green
