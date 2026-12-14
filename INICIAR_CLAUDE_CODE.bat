@echo off
setlocal
cd /d "%~dp0"
where claude >nul 2>nul
if errorlevel 1 (
  echo Claude Code CLI no esta disponible en este equipo.
  echo FinancIA2 no puede iniciar su instalacion autonoma sin Claude Code.
  echo Abre la aplicacion o instala Claude Code desde la documentacion oficial de Anthropic.
  echo Cuando Claude Code este disponible, abre esta carpeta como proyecto.
  start "" "https://docs.anthropic.com/en/docs/claude-code/overview"
  pause
  exit /b 1
)
claude
endlocal
