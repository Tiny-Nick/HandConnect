# HandLink 控制台启动器
#
# 由 启动HandLink控制台.bat 调起（bat 只负责转发参数，避免中文批处理被 cmd
# 解析错乱）。也可以手动跑：
#   powershell -NoProfile -ExecutionPolicy Bypass -File desktop\launch.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File desktop\launch.ps1 --page hand
#   powershell -NoProfile -ExecutionPolicy Bypass -File desktop\launch.ps1 -Check
#
# 解释器优先级：项目内 .venv -> 系统里已装好依赖的 Python -> 建 .venv 现装

param(
    [switch] $Check,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $Rest
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
try { $Host.UI.RawUI.WindowTitle = 'HandLink 控制台' } catch { }

trap {
    Write-Host ''
    Write-Host "  [错误] $($_.Exception.Message)" -ForegroundColor Red
    try { Read-Host '按回车关闭' | Out-Null } catch { }
    exit 1
}

$Required = 'PySide6 6.12 + PySide6-Fluent-Widgets 1.11 + opencv'


function Get-PyVersion([string] $exe) {
    try {
        $out = & $exe -c "import sys;print('%d.%d.%d' % sys.version_info[:3])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) { return ([string]$out).Trim() }
    } catch { }
    return $null
}

function Test-PySupported([string] $exe) {
    $v = Get-PyVersion $exe
    if (-not $v) { return $false }
    $parts = $v.Split('.')
    $major = [int]$parts[0]
    $minor = [int]$parts[1]
    if ($major -ne 3) { return ($major -gt 3) }
    return ($minor -ge 10)
}

function Test-PyDeps([string] $exe) {
    # 探的就是桌面端真正 import 的东西。三维页改成原生 OpenGL 之后已经不用
    # QtWebEngine 了，这里要是还留着 QtWebEngineWidgets，装完也永远判"缺依赖"。
    try {
        & $exe -c "import PySide6, PySide6.QtOpenGLWidgets, qfluentwidgets" 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch { return $false }
}

function Get-Candidates {
    $list = New-Object System.Collections.ArrayList
    $venv = Join-Path $root '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venv) { [void]$list.Add($venv) }
    foreach ($name in @('python', 'py')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source) { [void]$list.Add($cmd.Source) }
    }
    $paths = @(
        "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
        "$env:ProgramFiles\Python313\python.exe",
        "$env:ProgramFiles\Python312\python.exe",
        "$env:ProgramFiles\Python311\python.exe"
    )
    foreach ($p in $paths) {
        if (Test-Path -LiteralPath $p) { [void]$list.Add($p) }
    }
    return $list
}


# ── 挑解释器 ────────────────────────────────────────────────
$venvPy = Join-Path $root '.venv\Scripts\python.exe'
$ready = $null        # 依赖齐全，直接用
$builder = $null      # 版本够，可用来建 .venv

foreach ($cand in (Get-Candidates)) {
    if (-not (Test-PySupported $cand)) { continue }
    if (-not $builder -and $cand -ne $venvPy) { $builder = $cand }
    if (Test-PyDeps $cand) {
        $ready = $cand
        break
    }
}

if ($Check) {
    Write-Host "项目目录 : $root"
    Write-Host "已有 .venv: $(Test-Path -LiteralPath $venvPy)"
    foreach ($cand in (Get-Candidates)) {
        $v = Get-PyVersion $cand
        if (-not $v) { Write-Host ("  {0}  -> 不可用" -f $cand); continue }
        $deps = if (Test-PyDeps $cand) { '依赖齐全' } else { '缺依赖' }
        Write-Host ("  {0}  ->  {1}  {2}" -f $cand, $v, $deps)
    }
    if ($ready) { Write-Host "选用: $ready" } else { Write-Host "选用: 无（需要安装）" }
    exit 0
}

if (-not $ready) {
    $rebuild = $true
    if (-not $builder) {
        if (Test-Path -LiteralPath $venvPy) {
            # .venv 半残（删包 / 装了一半）：直接往里补装，不用再造一个
            $builder = $venvPy
            $rebuild = $false
        } else {
            Write-Host ''
            Write-Host '  [错误] 没找到 Python 3.10 以上版本。' -ForegroundColor Red
            Write-Host ''
            Write-Host '  请装一个 python.org 官方版（安装时勾选 "Add python.exe to PATH"），'
            Write-Host '  再双击本文件。应用商店版 Python 的用户目录路径太长，'
            Write-Host '  PySide6 装不进去，不推荐。'
            Write-Host ''
            Read-Host '按回车关闭' | Out-Null
            exit 1
        }
    }

    Write-Host ''
    Write-Host '  [缺少界面依赖]' -ForegroundColor Yellow
    Write-Host "    Python : $builder"
    Write-Host "    需要   : $Required"
    Write-Host ''
    Write-Host '  推荐做法：在本目录建一个独立 .venv 再装。不动系统 Python，不需要'
    Write-Host '  管理员权限，换机器也好清理。第一次下载几分钟，要联网。'
    Write-Host ''
    $answer = Read-Host '现在自动安装到 .venv 吗？[Y/n]'
    if ($answer -match '^\s*[nN]') {
        Write-Host ''
        Write-Host '  已取消。'
        Read-Host '按回车关闭' | Out-Null
        exit 1
    }

    if ($rebuild) {
        Write-Host ''
        Write-Host '  正在创建 .venv ...'
        & $builder -m venv .venv
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $venvPy)) {
            Write-Host ''
            Write-Host '  [错误] 创建 .venv 失败，上面有原始报错。' -ForegroundColor Red
            Read-Host '按回车关闭' | Out-Null
            exit 1
        }
    }

    Write-Host '  正在安装依赖（约 120 MB），请耐心等，不要关窗口 ...'
    Write-Host ''
    & $venvPy -m pip install --upgrade pip --quiet
    # 三维页是原生 OpenGL，不再需要 PySide6-WebEngine（省 130 MB）
    & $venvPy -m pip install 'PySide6-Essentials==6.12.0' 'PySide6-Addons==6.12.0'
    if ($LASTEXITCODE -ne 0) {
        Write-Host ''
        Write-Host '  [错误] PySide6 安装失败，上面有 pip 的原始报错。' -ForegroundColor Red
        Write-Host '  手动重试： .venv\Scripts\python.exe -m pip install PySide6 PySide6-Fluent-Widgets'
        Read-Host '按回车关闭' | Out-Null
        exit 1
    }
    & $venvPy -m pip install 'opencv-python-headless'
    & $venvPy -m pip install 'PySideSix-Frameless-Window==0.8.2' darkdetect pywin32
    & $venvPy -m pip install --no-deps 'PySide6-Fluent-Widgets==1.11.3'
    if (-not (Test-PyDeps $venvPy)) {
        Write-Host ''
        Write-Host '  [错误] 依赖装完但仍无法 import，请把上面的报错发出来。' -ForegroundColor Red
        Read-Host '按回车关闭' | Out-Null
        exit 1
    }
    Write-Host ''
    Write-Host '  装好了。' -ForegroundColor Green
    $ready = $venvPy
}

# ── 启动 ────────────────────────────────────────────────────
Write-Host ''
Write-Host "  Python : $ready"
Write-Host '  正在启动控制台 ...'
Write-Host ''

if ($Rest) {
    & $ready -m desktop @Rest
} else {
    & $ready -m desktop
}
$code = $LASTEXITCODE

if ($code -ne 0) {
    Write-Host ''
    Write-Host "  [错误] 控制台退出，代码 $code。详细日志在 desktop\logs\ 下。" -ForegroundColor Red
    Read-Host '按回车关闭' | Out-Null
}
exit $code
