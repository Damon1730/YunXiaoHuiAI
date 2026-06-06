@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul
title Stop Yunxiaohui Orchestrator
set FOUND=0
for /f "tokens=5" %%P in ('netstat -ano ^| findstr ":18790" ^| findstr "LISTENING"') do (
    echo Stopping orchestrator PID %%P ...
    taskkill /F /PID %%P /T >nul 2>&1
    set FOUND=1
)
if !FOUND!==0 (
    echo No running orchestrator found on port 18790.
) else (
    echo Orchestrator stopped.
)
echo.
echo Press any key to close.
pause >nul
