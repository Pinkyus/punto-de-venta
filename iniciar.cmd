@echo off
title Punto de venta
cd /d "%~dp0"
echo.
echo   Punto de venta corriendo.
echo.
echo   Caja      : http://localhost:8000
echo   Articulos : http://localhost:8000/articulos
echo.
echo   Deja esta ventana abierta. Ctrl+C para detener.
echo   (para arrancar sin ventana, usa iniciar-oculto.cmd)
echo.
start "" http://localhost:8000
"%LOCALAPPDATA%\Programs\Python\Python312\python.exe" app.py
echo.
echo El servidor se detuvo.
pause
