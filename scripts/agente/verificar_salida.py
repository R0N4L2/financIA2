"""Valida la salida de una herramienta del agente: una línea JSON válida, ``ok`` no falso y
por debajo de un presupuesto de tokens (estimado a 3,5 caracteres por token, como el arnés).

Uso:  financia2 market crypto-ohlcv BTC/USDT 1h --limit 20 | python scripts/agente/verificar_salida.py --max-tokens 500
"""

from __future__ import annotations

import argparse
import json
import sys

CHARS_POR_TOKEN = 3.5


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--max-tokens", type=int, default=500)
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):  # la consola de Windows usa cp1252
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    lines = [line for line in sys.stdin.read().splitlines() if line.strip()]
    if len(lines) != 1:
        print(f"ERROR: se esperaba 1 línea JSON y llegaron {len(lines)}")
        return 1
    payload = json.loads(lines[0])
    tokens = round(len(lines[0]) / CHARS_POR_TOKEN)
    resumen = {k: payload.get(k) for k in ("s", "src", "tf", "ok", "error", "msg") if k in payload}
    print(f"tokens~{tokens} (máx {args.max_tokens}) filas={len(payload.get('rows', []))} {resumen}")
    if payload.get("ok") is False:
        return 1
    return 0 if tokens <= args.max_tokens else 1


if __name__ == "__main__":
    sys.exit(main())
