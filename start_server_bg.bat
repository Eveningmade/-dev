@echo off
chcp 65001 >nul
title 启动 RPA 平台（后台运行，不占窗口）
cd /d "%~dp0backend"
if not exist data\logs mkdir data\logs

rem 动态定位 pythonw.exe：优先取 PATH 中 python.exe 同目录的 pythonw.exe
set "PYW="
for /f "delims=" %%i in ('where python 2^>nul') do (
    if not defined PYW if exist "%%~dpipythonw.exe" set "PYW=%%~dpipythonw.exe"
)
if not defined PYW if exist "<Python 安装目录>\pythonw.exe" set "PYW=<Python 安装目录>\pythonw.exe"

if not defined PYW (
    echo [错误] 未找到 pythonw.exe，请安装 Python 3 并加入 PATH，
    echo        或把本脚本里的 pythonw.exe 路径改成实际路径。
    echo.
    if /i not "%~1"=="-y" pause
    exit /b 1
)

echo ============================================
echo   正在后台启动 RPA 脚本运行平台
echo   日志：backend\data\logs\server.log
echo   停止：双击 stop_server.bat
echo ============================================

powershell -NoProfile -Command "$c=Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue; if($c){ Write-Host ('平台已经在运行：PID=' + $c[0].OwningProcess + '，无需重复启动'); exit 0 }; Start-Process -FilePath '%PYW%' -ArgumentList 'run.py' -WorkingDirectory (Get-Location).Path -WindowStyle Hidden -RedirectStandardOutput 'data\logs\server.log' -RedirectStandardError 'data\logs\server.err.log'; Start-Sleep -Seconds 6; $n=Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue; if($n){ Write-Host ('已启动，PID=' + $n[0].OwningProcess + '  访问 http://127.0.0.1:8000') } else { Write-Host '启动失败，请看 data\logs\server.err.log' }"

echo.
rem 加 -y 参数可跳过暂停，便于脚本/自动化调用
if /i not "%~1"=="-y" pause
