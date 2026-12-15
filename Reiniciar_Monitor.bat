@echo off
cd /d "%~dp0"
title Reiniciando Guardiao Protheus - Movidesk
set PY=py -3
where py >nul 2>nul || set PY=python
powershell -NoProfile -Command "$alvo = (Resolve-Path 'monitor.py').Path.ToLower(); $procs = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine.ToLower().Contains($alvo) -and $_.ProcessId -ne $PID }; foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }"
timeout /t 2 /nobreak >nul
start "Guardiao Protheus - Movidesk" cmd /k "cd /d ""%~dp0"" && %PY% monitor.py --open-browser"
timeout /t 2 /nobreak >nul
exit /b 0
