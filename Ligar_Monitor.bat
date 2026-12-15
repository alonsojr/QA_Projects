@echo off
cd /d "%~dp0"
title Guardiao Protheus v3 - Movidesk
set PY=py -3
where py >nul 2>nul || set PY=python
%PY% monitor.py --open-browser
echo.
echo O Guardiao foi encerrado. Se algo estranho aconteceu, veja a pasta logs.
pause
