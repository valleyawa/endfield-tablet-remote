# 生成桌面快捷方式（可重复运行）
# 由 AI 生成到工作区，你双击运行一次即可装上桌面快捷方式。

$ErrorActionPreference = 'Stop'

$Here    = Split-Path -Parent $MyInvocation.MyCommand.Path
$Launcher = Join-Path $Here 'launch_hotkeys.ps1'
$Desktop = [Environment]::GetFolderPath('Desktop')
$LnkPath = Join-Path $Desktop '终末地平板遥控.lnk'

if (-not (Test-Path $Launcher)) {
    Write-Host "找不到启动器：$Launcher" -ForegroundColor Red
    exit 1
}

Write-Host "启动器 : $Launcher"
Write-Host "桌面   : $Desktop"
Write-Host "快捷方式: $LnkPath"
Write-Host ''

$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut($LnkPath)
$Shortcut.TargetPath       = 'powershell.exe'
$Shortcut.Arguments        = "-NoProfile -ExecutionPolicy Bypass -File `"$Launcher`""
$Shortcut.WorkingDirectory = $Here
$Shortcut.Description      = '终末地跟跑：Alt+Q/S/E 控制平板视频'
$Shortcut.IconLocation     = "$env:SystemRoot\System32\shell32.dll,137"
$Shortcut.WindowStyle      = 1
$Shortcut.Save()

if (Test-Path $LnkPath) {
    Write-Host '✅ 快捷方式已创建' -ForegroundColor Green
    Write-Host ''
    Write-Host '双击它 → Windows 弹出管理员权限请求 → 点「是」→ 开始监听。' -ForegroundColor Cyan
    Write-Host '（右键快捷方式 → 属性 → 高级 → 可勾选「以管理员身份运行」，就不再每次确认。）'
} else {
    Write-Host '❌ 创建失败' -ForegroundColor Red
    exit 1
}
