@echo off
chcp 65001 >nul
title 执行节点 Agent
cd /d "%~dp0agent"
echo ============================================
echo   执行节点 Agent 启动中 ...
echo   首次使用请先在本目录创建 config.json
echo   或使用参数: start_agent.bat --server http://IP:8000 --key 令牌
echo ============================================
python worker_agent.py %*
pause
