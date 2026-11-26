# 终末地平板遥控 启动器
# 作用：双击后自动请求管理员权限（UAC 弹窗），允许后启动热键程序。
# 为什么要管理员：终末地以管理员级别运行，Windows 的 UIPI 规则下
#   普通权限进程的键盘钩子收不到发往高权限窗口的按键。

$ErrorActionPreference = 'Stop'

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Target    = Join-Path $ScriptDir 'tablet_hotkeys.py'
$LogFile    = Join-Path $ScriptDir 'last_run.log'

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $pr = New-Object Security.Principal.WindowsPrincipal($id)
    return $pr.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not (Test-Path $Target)) {
    Write-Host "找不到主程序：$Target" -ForegroundColor Red
    Write-Host "请确认这个启动器和 tablet_hotkeys.py 在同一个文件夹。" -ForegroundColor Yellow
    Read-Host "按 Enter 关闭"
    exit 1
}

# 自动定位 python
$Python = $null
foreach ($cand in @(
    (Get-Command python.exe -ErrorAction SilentlyContinue | Select-Object -First 1).Source,
    (Get-Command python3.exe -ErrorAction SilentlyContinue | Select-Object -First 1).Source,
    "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe"
)) {
    if ($cand -and (Test-Path $cand)) { $Python = $cand; break }
}
if (-not $Python) {
    Write-Host "找不到 Python。请先安装 Python 3.8+ 并勾选 Add to PATH。" -ForegroundColor Red
    Read-Host "按 Enter 关闭"
    exit 1
}

if (-not (Test-Admin)) {
    Write-Host "正在请求管理员权限……（Windows 会弹出确认框，请点『是』）" -ForegroundColor Cyan
    try {
        # 提权重启自己，-NoExit 让窗口留住以便看日志
        $argList = @(
            '-NoProfile', '-ExecutionPolicy', 'Bypass',
            '-NoExit', '-File', "`"$($MyInvocation.MyCommand.Path)`""
        )
        Start-Process -FilePath 'powershell.exe' -ArgumentList $argList -Verb RunAs | Out-Null
    } catch {
        Write-Host "提权失败或被取消：$($_.Exception.Message)" -ForegroundColor Red
        Write-Host "备选：右键这个快捷方式 → 以管理员身份运行。" -ForegroundColor Yellow
        Read-Host "按 Enter 关闭"
    }
    exit 0
}

# 到这里已是管理员
# ---- 编码修正 ----
# 中文乱码的根因：控制台用系统旧代码页(GBK)去解码 Python 输出的 UTF-8 字节。
# 三处都要对齐成 UTF-8，缺一个就会乱码。
try { chcp 65001 > $null } catch {}
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding  = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding           = New-Object System.Text.UTF8Encoding($false)
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'

$Host.UI.RawUI.WindowTitle = '终末地平板遥控 - 热键运行中'
Write-Host '================================================' -ForegroundColor DarkGray
Write-Host '  终末地跟跑 · 平板视频遥控' -ForegroundColor Green
Write-Host '================================================' -ForegroundColor DarkGray
Write-Host '  Alt+Q    平板视频后退 5 秒'
Write-Host '  Alt+E    平板视频前进 5 秒'
Write-Host '  鼠标侧键  平板视频暂停/播放'
Write-Host ''
Write-Host '  视频看到哪里卡住，按 Alt+Q / Alt+E 微调即可。'
Write-Host '  关闭这个窗口（或按 Ctrl+C）就停止监听。'
Write-Host '================================================' -ForegroundColor DarkGray
Write-Host ''

Set-Location $ScriptDir

# 顺便把输出留一份到日志，出问题时好查
& $Python $Target --send 2>&1 | Tee-Object -FilePath $LogFile
$code = $LASTEXITCODE

Write-Host ''
Write-Host "程序已退出（代码 $code）。日志：$LogFile" -ForegroundColor DarkGray
Read-Host '按 Enter 关闭窗口'
