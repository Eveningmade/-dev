@echo off
chcp 65001 >nul
title 停止 RPA 平台

powershell -NoProfile -Command "$c=Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue; if($c){ foreach($x in $c){ try { Stop-Process -Id $x.OwningProcess -Force -ErrorAction Stop; Write-Host ('已停止，PID=' + $x.OwningProcess) } catch { Write-Host ('停止失败：' + $_.Exception.Message) } } } else { Write-Host '平台没在运行（8000 端口没有监听）' }"

echo.
rem 加 -y 参数可跳过暂停，便于脚本/自动化调用
if /i not "%~1"=="-y" pause
