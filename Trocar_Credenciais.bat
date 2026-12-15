@echo off
cd /d "%~dp0"
title Configurar credenciais - Guardiao Protheus
set PY=py -3
where py >nul 2>nul || set PY=python
%PY% monitor.py --config
echo.
pause
