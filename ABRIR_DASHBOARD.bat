@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
if not exist ".venv\Scripts\python.exe" (
  echo FinancIA2 aun no esta instalado. Haz doble clic en INSTALAR_FINANCIA2.bat primero.
  pause
  exit /b 1
)
echo Actualizando senales con datos publicos de mercado (modo paper)...
".venv\Scripts\python.exe" -m financia2.cli senales
echo.
echo Generando el dashboard...
".venv\Scripts\python.exe" -m financia2.cli dashboard
if errorlevel 1 pause
endlocal
