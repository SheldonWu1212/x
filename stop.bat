@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PORT=8000"
if exist ".env" (
  for /f "usebackq eol=# tokens=1,* delims==" %%a in (".env") do if /i "%%a"=="PORT" if not "%%b"=="" set "PORT=%%b"
)
set "FOUND="
rem 停止占用平台端口的 Python 进程（无论是桌面图标还是 start.bat 启动的）
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":%PORT% .*LISTENING"') do (
  tasklist /FI "PID eq %%p" | findstr /i "python" >nul && taskkill /PID %%p /F >nul 2>nul && set "FOUND=1"
)
del "data\server.pid" >nul 2>nul
if defined FOUND (
  echo 平台已停止。
) else (
  echo 平台当前没有在运行。
)
timeout /t 3 >nul
