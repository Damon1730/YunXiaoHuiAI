@echo off
REM Yunxiaohui Orchestrator launcher (double-click).
REM CRLF + GBK encoded so cmd.exe parses it correctly on zh-CN Windows.
cd /d "%~dp0"

REM -- locate Python: prefer known absolute path, fallback to PATH --
set "PY=C:\Python314\python.exe"
if not exist "%PY%" set "PY=python"

echo Starting Yunxiaohui Orchestrator...
echo Console: http://127.0.0.1:18790
echo (Keep this window open. Press Ctrl+C to stop.)
echo.

"%PY%" orchestrator.py

echo.
echo Orchestrator exited. Press any key to close.
pause >nul
