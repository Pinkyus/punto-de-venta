@echo off
title Respaldos del punto de venta
cd /d "%~dp0"
set PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe
echo.
echo   1) Respaldar ahora
echo   2) Ver estado de los respaldos
echo   3) Restaurar desde un respaldo
echo.
set /p OP=  Opcion [1/2/3]:
if "%OP%"=="2" ( "%PY%" respaldo.py estado & goto fin )
if "%OP%"=="3" ( "%PY%" respaldo.py restaurar & goto fin )
"%PY%" respaldo.py
:fin
echo.
pause
