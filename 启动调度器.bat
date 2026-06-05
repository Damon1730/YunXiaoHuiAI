@echo off
REM 云小绘调度器 V0.1 启动器（双击运行）
REM 强制 UTF-8 防中文乱码，切到脚本目录，用绝对路径调 Python 启动调度器。
chcp 65001 >nul
cd /d "%~dp0"
title 云小绘调度器 V0.1

REM ── 定位 Python：优先用本机已知绝对路径，找不到再退回 PATH ──
set "PY=C:\Python314\python.exe"
if not exist "%PY%" (
    where python >nul 2>nul && set "PY=python"
)
if not exist "%PY%" if not "%PY%"=="python" (
    echo [错误] 找不到 Python，请确认已安装 C:\Python314\python.exe 或把 python 加入 PATH。
    echo.
    pause
    exit /b 1
)

echo 正在启动云小绘调度器…浏览器将自动打开 http://127.0.0.1:18790
echo （本窗口为调度器服务，请勿关闭；要停止调度器请关闭此窗口或按 Ctrl+C）
echo.

"%PY%" orchestrator.py

echo.
echo 调度器已退出。按任意键关闭窗口。
pause >nul
