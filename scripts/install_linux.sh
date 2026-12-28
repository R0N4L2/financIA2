#!/usr/bin/env bash
# FinancIA2 - instalador local para Linux y WSL (equivalente a install_windows.ps1).
# No usa sudo, no borra datos y no habilita trading real (solo modo paper).
# Uso: bash scripts/install_linux.sh [--allow-python-install] [--skip-tests] [--agents] [--research]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
mkdir -p logs data/runtime data/lake/bronze data/lake/silver data/lake/gold
LOG="$ROOT/logs/install_linux.log"
exec > >(tee -a "$LOG") 2>&1

SKIP_TESTS=0; ALLOW_PY=0; EXTRAS="providers,dev"
for arg in "$@"; do
  case "$arg" in
    --skip-tests) SKIP_TESTS=1 ;;
    --allow-python-install) ALLOW_PY=1 ;;
    --agents) EXTRAS="$EXTRAS,agents" ;;
    --research) EXTRAS="$EXTRAS,research" ;;
    *) echo "Opción desconocida: $arg"; exit 2 ;;
  esac
done

fail() { echo; echo "ERROR: $*"; echo "No se han borrado datos ni habilitado trading real. Log: $LOG"; exit 1; }
step() { echo; echo "==> $*"; }

echo "FinancIA2 - Instalador local para Linux/WSL (modo paper, sin dinero real)"
echo "Carpeta: $ROOT"

step "Revisando el computador"
[ "$(uname -s)" = Linux ] || fail "Este instalador es solo para Linux y WSL (en Windows usa INSTALAR_FINANCIA2.bat)."
RAM_GB=$(awk '/MemTotal/ {printf "%.1f", $2/1048576}' /proc/meminfo 2>/dev/null || echo 0)
PROFILE=$(awk -v r="$RAM_GB" 'BEGIN{print (r>=64)?"high":(r>=32)?"recommended":(r>=15)?"balanced":"minimum"}')
echo "CPU: $(nproc) hilos  ·  RAM: $RAM_GB GB -> perfil '$PROFILE'"
command -v nvidia-smi >/dev/null && echo "GPU NVIDIA: $(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>/dev/null | head -1) (opcional)"
FREE_GB=$(df -Pk "$ROOT" | awk 'NR==2 {printf "%.1f", $4/1048576}')
echo "Espacio libre: $FREE_GB GB"
awk -v f="$FREE_GB" 'BEGIN{exit !(f<8)}' && fail "Espacio insuficiente ($FREE_GB GB; se necesitan al menos 8 GB)."

step "Buscando Python 3.11 o 3.12 (64 bits)"
PY=""
for c in python3.11 python3.12 python3; do
  if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(0 if sys.version_info[:2] in ((3,11),(3,12)) and sys.maxsize > 2**32 else 1)' 2>/dev/null; then
    PY="$(command -v "$c")"; break
  fi
done
export PATH="$HOME/.local/bin:$PATH"
if [ -z "$PY" ]; then
  # Distros nuevas (p. ej. Ubuntu 26.04) solo traen Python 3.13+: uv instala un 3.12 privado en $HOME, sin sudo.
  if ! command -v uv >/dev/null; then
    if [ "$ALLOW_PY" -eq 0 ] && [ -t 0 ]; then
      echo "No hay Python 3.11/3.12. FinancIA2 puede instalar uv (astral.sh) y un Python 3.12 privado en tu usuario"
      echo "(sin sudo, ~60 MB, en ~/.local). Se quita borrando ~/.local/bin/uv y ~/.local/share/uv."
      read -r -p "¿Autorizas instalarlo? (S/N) " ans; [[ "$ans" =~ ^([sSyY]|[sS][iIíÍ]|[yY][eE][sS])$ ]] && ALLOW_PY=1
    fi
    [ "$ALLOW_PY" -eq 1 ] || fail "Se necesita Python 3.11 o 3.12. Repite con --allow-python-install para instalarlo sin sudo."
    curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh || fail "No se pudo instalar uv."
  fi
  USE_UV=1
  echo "Python: 3.12 gestionado por uv"
else
  echo "Python: $PY"
fi

step "Preparando el entorno aislado (.venv)"
if ! .venv/bin/python -m pip --version >/dev/null 2>&1; then
  [ -e .venv ] && fail "Existe .venv pero está dañado, incompleto o es de Windows. No se sobrescribió; renómbralo y repite."
  if [ "${USE_UV:-0}" -eq 1 ]; then
    uv venv --seed --python 3.12 .venv || fail "uv no pudo crear .venv con Python 3.12."
  else
    # Sin el paquete venv, Debian/Ubuntu dejan un .venv a medias: se comprueba antes de crear nada.
    "$PY" -c 'import ensurepip, venv' 2>/dev/null || fail "A Python le falta el módulo venv. En Ubuntu/WSL: sudo apt install $("$PY" -c 'import sys; print("python%d.%d-venv" % sys.version_info[:2])')"
    "$PY" -m venv .venv || fail "No se pudo crear .venv."
  fi
fi

step "Instalando dependencias (puede tardar unos minutos)"
.venv/bin/python -m pip install --upgrade pip --quiet --disable-pip-version-check || fail "Falló la actualización de pip."
.venv/bin/python -m pip install -e ".[$EXTRAS]" --quiet --disable-pip-version-check || fail "Falló la instalación de dependencias."

# Nunca reemplazar un .env existente.
[ -f .env ] || { [ -f .env.example ] && cp .env.example .env; }

export POLARS_MAX_THREADS=4 OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2 PYTHONUTF8=1

step "Verificando la instalación"
.venv/bin/python -m financia2.cli init-db || fail "No se pudo inicializar DuckDB."
.venv/bin/python -m financia2.cli validate-config || fail "La configuración no superó la validación."
.venv/bin/python -m financia2.cli doctor || fail "El diagnóstico local reportó un error."
TESTS="skipped"
if [ "$SKIP_TESTS" -eq 0 ]; then
  PYTEST_OUT="$(mktemp)"
  .venv/bin/python -m pytest -p no:cacheprovider | tee "$PYTEST_OUT" || fail "Fallaron tests."
  TESTS="$(tail -1 "$PYTEST_OUT")"; rm -f "$PYTEST_OUT"
fi

cat > data/runtime/installation_report.json <<EOF
{"project": "FinancIA2", "status": "$([ "$SKIP_TESTS" -eq 1 ] && echo installed_tests_skipped || echo installed_tests_passed)",
 "created_at_utc": "$(date -u +%Y-%m-%dT%H:%M:%SZ)", "operating_system": "$(uname -srm)",
 "ram_total_gb": $RAM_GB, "hardware_profile": "$PROFILE", "python_version": "$(.venv/bin/python --version 2>&1)",
 "installed_extras": "$EXTRAS", "free_disk_gb_at_install": $FREE_GB, "tests": "$TESTS",
 "trading_mode": "paper", "real_trading_enabled": false, "log_path": "$LOG"}
EOF

echo
echo "Instalación completada en modo paper (sin dinero real). Tests: $TESTS"
echo "Señales:   .venv/bin/financia2 senales"
echo "Dashboard: .venv/bin/financia2 dashboard"
