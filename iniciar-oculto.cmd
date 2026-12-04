@echo off
rem Arranca el punto de venta sin ventana: queda un icono junto al reloj.
rem Si ya esta corriendo, avisa y no abre otro.
cd /d "%~dp0"
start "" "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" "%~dp0vigilante.py"
