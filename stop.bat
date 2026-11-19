@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PIDFILE=data\server.pid"
if not exist "%PIDFILE%" (
  echo 平台当前没有在后台运行。
  pause
  exit /b 0
)
set /p PID=<"%PIDFILE%"
tasklist /FI "PID eq %PID%" /FI "IMAGENAME eq pythonw.exe" | find "%PID%" >nul
if errorlevel 1 (
  echo 平台当前没有在后台运行。
) else (
  taskkill /PID %PID% /F >nul && echo 平台已停止。
)
del "%PIDFILE%" >nul 2>nul
pause
