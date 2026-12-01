# 打「拷走就能用」的整包（Inno Setup 安装包的输入）
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\pack\build_bundle.ps1
#
# 产物：dist\HandLink\（HandLink.exe + _internal），约 250 MB；
# 之后跑 tools\pack\build_installer.ps1 压成安装包。

param([switch] $Clean)

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$root = Split-Path -Parent (Split-Path -Parent $here)
Set-Location -LiteralPath $root

$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) { throw "没有 .venv，先跑一次 启动HandLink控制台.bat" }

if ($Clean -or -not (Test-Path -LiteralPath (Join-Path $root 'dist\HandLink'))) {
    foreach ($dir in @('dist\HandLink', ".tmp\pack")) {
        $p = Join-Path $root $dir
        if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Recurse -Force }
    }
}

Write-Host '  正在打包（首次 2~4 分钟）...' -ForegroundColor Cyan
& $py -m PyInstaller --noconfirm --distpath (Join-Path $root 'dist') `
    --workpath (Join-Path $root '.tmp\pack') `
    (Join-Path $here 'HandLink.spec')
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失败（代码 $LASTEXITCODE）" }

$exe = Join-Path $root 'dist\HandLink\HandLink.exe'
if (-not (Test-Path -LiteralPath $exe)) { throw "没找到 $exe" }
$size = (Get-ChildItem -LiteralPath (Join-Path $root 'dist\HandLink') -Recurse |
         Measure-Object -Property Length -Sum).Sum / 1MB
Write-Host ''
Write-Host ("  已生成 dist\HandLink（{0:N0} MB）" -f $size) -ForegroundColor Green
Write-Host '  下一步：tools\pack\build_installer.ps1' -ForegroundColor Green
