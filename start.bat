@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 通知单与专项计划录入平台

where python >nul 2>nul
if errorlevel 1 (
  echo 未找到 Python。请先从 https://www.python.org/downloads/ 安装 Python 3.10 或更高版本，
  echo 安装时勾选 "Add python.exe to PATH"，然后重新双击本文件。
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo 首次运行，正在安装依赖，请稍候……
  python -m venv .venv || goto :fail
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :fail
)

rem 读取 .env 中的配置（如 ANTHROPIC_API_KEY）
if exist ".env" (
  for /f "usebackq eol=# tokens=1,* delims==" %%a in (".env") do if not "%%b"=="" set "%%a=%%b"
)

if "%PORT%"=="" set PORT=8000
echo.
echo 平台已启动：本机打开 http://localhost:%PORT%
echo 同一局域网的其他电脑打开 http://本机IP:%PORT%（本机IP可用 ipconfig 查看）
echo 关闭本窗口即停止平台。
echo.
start "" http://localhost:%PORT%
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 0.0.0.0 --port %PORT%
pause
exit /b 0

:fail
echo 安装失败，请检查网络后重试。
pause
exit /b 1
