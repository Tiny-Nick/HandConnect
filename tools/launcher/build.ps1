# 重新生成仓库根目录的 HandLink.exe（双击即用，无控制台窗口）
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\launcher\build.ps1
#
# 只在「改了启动器 / 换了图标 / 想给别人发一份」时需要跑。装完依赖后第一次跑
# 会下载 PyInstaller（约 5 MB）。产物：<仓库根>\HandLink.exe（约 8 MB）。
# 注意：exe 里不含 PySide6，它仍然调用本目录的 .venv，所以换机器要连带 .venv
# 一起拷（或者让对方跑一次 启动HandLink控制台.bat）。

param([switch] $SkipIcon)

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$root = Split-Path -Parent (Split-Path -Parent $here)
Set-Location -LiteralPath $root

$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) {
    throw "没有 .venv。先双击 启动HandLink控制台.bat 装一次依赖。"
}

if (-not (Test-Path -LiteralPath (Join-Path $here 'HandLink.ico')) -or -not $SkipIcon) {
    & $py (Join-Path $here 'make_icon.py')
    if ($LASTEXITCODE -ne 0) { throw "生成图标失败（代码 $LASTEXITCODE）" }
}

& $py -m PyInstaller --noconfirm --clean --onefile --noconsole `
    --name HandLink `
    --icon (Join-Path $here 'HandLink.ico') `
    --version-file (Join-Path $here 'version.txt') `
    --distpath $root `
    --workpath (Join-Path $root '.tmp\pyinstaller') `
    --specpath (Join-Path $root '.tmp') `
    --exclude-module tkinter `
    --exclude-module unittest `
    --exclude-module pydoc `
    (Join-Path $here 'handlink_launcher.py')

if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失败（代码 $LASTEXITCODE）" }

$exe = Join-Path $root 'HandLink.exe'
if (-not (Test-Path -LiteralPath $exe)) { throw "没找到产物 $exe" }
$mb = [math]::Round((Get-Item -LiteralPath $exe).Length / 1MB, 1)
Write-Host ''
Write-Host "  已生成 $exe（$mb MB）" -ForegroundColor Green
Write-Host '  双击它就能起控制台，不弹黑框。' -ForegroundColor Green
