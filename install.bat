@echo off
chcp 65001 >nul
title 安装依赖 - RPA 脚本运行平台
cd /d "%~dp0backend"
echo 正在安装后端依赖（使用清华源加速）...
python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
echo.
echo 安装完成。双击 start_server.bat 启动平台。
pause
