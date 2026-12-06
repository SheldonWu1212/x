# 一键更新：从 GitHub 下载最新代码覆盖到平台文件夹（保留 .env、data、.venv），安装新组件并重启平台
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$url = 'https://codeload.github.com/SheldonWu1212/x/zip/refs/heads/claude/bold-cannon-w09153'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$port = 8000
$envFile = Join-Path $root '.env'
if (Test-Path $envFile) {
  foreach ($line in Get-Content $envFile -Encoding UTF8) {
    if ($line -match '^\s*PORT\s*=\s*(\d+)\s*$') { $port = [int]$Matches[1] }
  }
}

$tmp = Join-Path $env:TEMP ('notice-update-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp | Out-Null
try {
  Write-Host '[1/4] 正在下载最新版本……'
  $zip = Join-Path $tmp 'code.zip'
  Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
  Expand-Archive -Path $zip -DestinationPath $tmp
  $src = Get-ChildItem -Path $tmp -Directory | Select-Object -First 1
  if (-not $src -or -not (Test-Path (Join-Path $src.FullName 'app\main.py'))) { throw '下载的文件不完整' }

  Write-Host '[2/4] 正在停止平台……'
  $pids = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
    Select-Object -ExpandProperty OwningProcess -Unique
  foreach ($p in $pids) {
    $proc = Get-Process -Id $p -ErrorAction SilentlyContinue
    if ($proc -and $proc.ProcessName -like 'python*') { Stop-Process -Id $p -Force }
  }
  Start-Sleep -Seconds 1

  Write-Host '[3/4] 正在更新文件……'
  # update.bat 正在运行，不能覆盖；.env、data、.venv 不在下载包里，不受影响
  robocopy $src.FullName $root /E /XF update.bat /NFL /NDL /NJH /NJS /NP | Out-Null
  if ($LASTEXITCODE -ge 8) { throw "复制文件失败（robocopy 代码 $LASTEXITCODE）" }
  $global:LASTEXITCODE = 0

  $py = Join-Path $root '.venv\Scripts\python.exe'
  if (Test-Path $py) {
    & $py -m pip install -q --disable-pip-version-check -r (Join-Path $root 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw '安装组件失败，请检查网络' }
  } else {
    Write-Host '尚未安装运行环境，请更新后双击 setup.bat。'
    return
  }

  Write-Host '[4/4] 正在启动平台……'
  Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\wscript.exe') -ArgumentList ('"' + (Join-Path $root 'launch.vbs') + '"')
  $ver = (Select-String -Path (Join-Path $root 'app\__init__.py') -Pattern 'VERSION = "(.+)"').Matches[0].Groups[1].Value
  Write-Host ''
  Write-Host "更新完成，当前版本 v$ver。网页右上角显示这个版本号、顶部没有红条即为成功。"
}
finally {
  Remove-Item -Path $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
