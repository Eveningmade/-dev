@echo off
chcp 65001 >nul
title RPA 脚本运行平台
cd /d "%~dp0backend"
if not exist "%~dp0backend\data" mkdir "%~dp0backend\data"
echo ============================================
echo   RPA 脚本运行平台 正在启动 ...
echo   浏览器访问: http://127.0.0.1:8000
echo   局域网访问: http://本机IP:8000
echo   默认账号  : admin / change-me
echo ============================================
python run.py %*
pause
