@echo off
chcp 65001 >nul
REM Yunxiaohui Orchestrator launcher. ASCII name to avoid filename codepage issues.
cd /d "%~dp0"
title Yunxiaohui Orchestrator

set "PY=C:\Python314\python.exe"
if not exist "%PY%" set "PY=python"

echo Starting Yunxiaohui Orchestrator...
echo Console: http://127.0.0.1:18790
echo (Keep this window open. Press Ctrl+C to stop.)
echo.

"%PY%" orchestrator.py
set RC=%ERRORLEVEL%

echo.
echo Orchestrator exited with code %RC%.
echo If it exited immediately, read the error above.
pause >nul
