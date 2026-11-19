@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 安装 通知单与专项计划录入平台

where python >nul 2>nul
if errorlevel 1 (
  echo 未找到 Python。请先从 https://www.python.org/downloads/ 安装 Python 3.10 或更高版本，
  echo 安装时勾选 "Add python.exe to PATH"，然后重新双击本文件。
  pause
  exit /b 1
)

echo [1/3] 正在安装运行环境，首次需要几分钟，请稍候……
if not exist ".venv\Scripts\python.exe" (
  python -m venv .venv || goto :fail
)
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt || goto :fail

echo [2/3] 正在创建桌面图标……
choice /c YN /m "是否设置开机自动启动平台（推荐）"
if errorlevel 2 (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0shortcuts.ps1" || goto :fail
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0shortcuts.ps1" -AutoStart || goto :fail
)

echo [3/3] 正在启动平台……
wscript "%~dp0launch.vbs"
echo.
echo 安装完成！以后双击桌面上的“通知单录入平台”图标即可打开。
echo 首次启动时如果 Windows 防火墙弹窗询问，请点“允许访问”。
pause
exit /b 0

:fail
echo.
echo 安装失败，请检查网络后重新双击 setup.bat；仍失败请把本窗口截图发给开发人员。
pause
exit /b 1
