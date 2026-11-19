# 创建桌面图标；带 -AutoStart 时同时设置开机自动启动（不打开浏览器）
param([switch]$AutoStart)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$ws = New-Object -ComObject WScript.Shell
$wscript = Join-Path $env:SystemRoot 'System32\wscript.exe'
$launch = '"' + (Join-Path $root 'launch.vbs') + '"'
$icon = Join-Path $root 'app\static\favicon.ico'

$desktop = [Environment]::GetFolderPath('Desktop')
$lnk = $ws.CreateShortcut((Join-Path $desktop '通知单录入平台.lnk'))
$lnk.TargetPath = $wscript
$lnk.Arguments = $launch
$lnk.WorkingDirectory = $root
$lnk.IconLocation = $icon
$lnk.Description = '打开通知单与专项计划录入平台'
$lnk.Save()
Write-Host '已创建桌面图标：通知单录入平台'

$startupLnk = Join-Path ([Environment]::GetFolderPath('Startup')) '通知单录入平台.lnk'
if ($AutoStart) {
  $s = $ws.CreateShortcut($startupLnk)
  $s.TargetPath = $wscript
  $s.Arguments = "$launch nobrowser"
  $s.WorkingDirectory = $root
  $s.IconLocation = $icon
  $s.Save()
  Write-Host '已设置开机自动启动'
} elseif (Test-Path $startupLnk) {
  Remove-Item $startupLnk
  Write-Host '已取消开机自动启动'
}
