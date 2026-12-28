@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
if not exist ".venv\Scripts\pythonw.exe" (
  echo FinancIA2 aun no esta instalado. Haz doble clic en INSTALAR_FINANCIA2.bat primero.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -c "import webview" >nul 2>&1
if errorlevel 1 (
  echo Preparando la app por primera vez ^(descarga pequena, solo dentro de esta carpeta^)...
  ".venv\Scripts\python.exe" -m pip install -e ".[app]" --quiet --disable-pip-version-check
  if errorlevel 1 (
    echo No se pudo preparar la app. Revisa tu conexion a Internet y vuelve a intentarlo.
    pause
    exit /b 1
  )
)
start "" ".venv\Scripts\pythonw.exe" -m financia2.desktop
endlocal
