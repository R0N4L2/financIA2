@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
echo Instalando FinancIA2 (modo paper, sin dinero real)...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install_windows.ps1" %*
set RC=%ERRORLEVEL%
echo.
if "%RC%"=="0" (echo Listo. Puedes cerrar esta ventana.) else (echo Hubo un problema. Abre Claude Code en esta carpeta y escribe: Repara la instalacion de FinancIA2.)
pause
endlocal & exit /b %RC%
