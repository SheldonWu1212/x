@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 更新 通知单录入平台
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0update.ps1"
if errorlevel 1 (
  echo.
  echo 更新失败，请把本窗口截图发给开发人员。
)
pause
