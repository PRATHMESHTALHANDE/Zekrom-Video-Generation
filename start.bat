@echo off
title Zekrom Studio
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start_studio.ps1" %*
if errorlevel 1 (
  echo.
  echo Zekrom Studio stopped with an error.
  pause
)
