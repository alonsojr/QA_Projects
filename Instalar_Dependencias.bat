@echo off
cd /d "%~dp0"
title Instalar dependencias - Guardiao Protheus
set PY=py -3
where py >nul 2>nul || set PY=python
echo Instalando as bibliotecas necessarias (flask, requests, keyring)...
%PY% -m pip install -r requirements.txt
echo.
echo Se apareceu algum erro acima, copie a mensagem e procure o TI.
pause
