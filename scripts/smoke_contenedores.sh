#!/usr/bin/env bash
# Prueba de humo de los contenedores de FinancIA2 (sin Internet, datos sintéticos).
#
# Usa un proyecto compose propio ("financia2-smoke") para NO tocar los volúmenes
# reales del usuario. Funciona con Docker o con Kiri:
#   bash scripts/smoke_contenedores.sh
#   DOCKER=kiri bash scripts/smoke_contenedores.sh
#
# Opciones:
#   --limpiar     al terminar, borra también los volúmenes del proyecto de prueba.
#   --sin-build   no reconstruye la imagen (usa financia2:local ya existente).
#
# Variables: DOCKER (por defecto "docker"), FINANCIA2_PUERTO_DASHBOARD (por defecto 18050).
set -euo pipefail

DOCKER="${DOCKER:-docker}"
PROYECTO="financia2-smoke"
PUERTO="${FINANCIA2_PUERTO_DASHBOARD:-18050}"
LIMPIAR=0
CONSTRUIR=1
for arg in "$@"; do
  case "$arg" in
    --limpiar) LIMPIAR=1 ;;
    --sin-build) CONSTRUIR=0 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "Opción desconocida: $arg" >&2; exit 2 ;;
  esac
done

RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$RAIZ"
export FINANCIA2_PUERTO_DASHBOARD="$PUERTO"
PY="$(command -v python3 || command -v python)"

compose() { "$DOCKER" compose -p "$PROYECTO" -f "$RAIZ/compose.yaml" "$@"; }
paso() { printf '\n==> %s\n' "$*"; }

tmp="$(mktemp -d)"
terminar() {
  codigo=$?
  paso "Deteniendo contenedores de prueba"
  if [ "$LIMPIAR" -eq 1 ]; then
    compose down -v --remove-orphans || true
  else
    compose down --remove-orphans || true
    echo "Volúmenes de '$PROYECTO' conservados (usa --limpiar para borrarlos)."
  fi
  rm -rf "$tmp"
  if [ "$codigo" -eq 0 ]; then
    printf '\nPRUEBA DE HUMO SUPERADA.\n'
  else
    printf '\nPRUEBA DE HUMO FALLIDA (código %s).\n' "$codigo" >&2
  fi
  exit "$codigo"
}
trap terminar EXIT

paso "Validando compose.yaml"
compose config -q

if [ "$CONSTRUIR" -eq 1 ]; then
  paso "Construyendo la imagen financia2:local"
  compose build ingesta
fi

paso "Validando la configuración dentro del contenedor"
compose run --rm --no-deps ingesta validate-config

paso "Generando datos OHLCV sintéticos (sin Internet)"
"$PY" "$RAIZ/scripts/generar_ohlcv_sintetico.py" --salida "$tmp/demo.csv" --barras 1500 --semilla 7
chmod -R a+rX "$tmp"

paso "Ingestando el CSV sintético en el Data Lake de prueba"
compose run --rm --no-deps -v "$tmp:/entrada:ro" ingesta ingesta DEMO/USDT --csv /entrada/demo.csv

paso "Calculando señales y generando el dashboard (sin red)"
compose run --rm --no-deps senales ciclo senales DEMO/USDT --una-vez --salida-dashboard /app/data/web/index.html

paso "Arrancando el dashboard en http://127.0.0.1:$PUERTO/"
compose up -d --no-build dashboard

ok=0
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:$PUERTO/" -o "$tmp/index.html" 2>/dev/null; then
    ok=1
    break
  fi
  sleep 2
done
if [ "$ok" -ne 1 ]; then
  echo "El dashboard no respondió en http://127.0.0.1:$PUERTO/" >&2
  compose logs dashboard >&2 || true
  exit 1
fi
if ! grep -q "DEMO/USDT" "$tmp/index.html"; then
  echo "El dashboard respondió, pero la página no contiene la señal de DEMO/USDT." >&2
  exit 1
fi
echo "Dashboard OK: la página muestra la señal de DEMO/USDT."

paso "Estado del contenedor del dashboard"
compose ps dashboard
