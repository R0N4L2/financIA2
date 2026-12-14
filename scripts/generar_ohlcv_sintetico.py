#!/usr/bin/env python3
"""Genera un CSV OHLCV diario sintético y determinista (solo biblioteca estándar).

Pensado para pruebas de humo sin Internet. Paseo aleatorio geométrico con semilla
fija: misma semilla y mismo día de ejecución => mismo archivo.

Columnas: timestamp,open,high,low,close,volume (timestamp ISO, p. ej. 2021-01-01T00:00:00).
Por defecto la última vela es de hace 2 días (UTC): no se descarta como incompleta
y los datos no parecen obsoletos.

Uso:
    python scripts/generar_ohlcv_sintetico.py --salida demo.csv --barras 1500 --semilla 7
"""

from __future__ import annotations

import argparse
import csv
import math
import random
from datetime import UTC, date, datetime, timedelta
from pathlib import Path


def generar(barras: int, semilla: int, inicio: date | None, fin: date) -> list[tuple]:
    if barras < 1:
        raise ValueError("--barras debe ser >= 1")
    ultimo_inicio_valido = fin - timedelta(days=barras - 1)
    if inicio is None or inicio > ultimo_inicio_valido:
        # Por defecto (o si el inicio pedido no cabe) la serie termina exactamente en "fin".
        inicio = ultimo_inicio_valido

    rng = random.Random(semilla)
    precio = 100.0
    filas = []
    for i in range(barras):
        dia = inicio + timedelta(days=i)
        apertura = precio
        retorno = rng.gauss(0.0003, 0.02)
        cierre = max(apertura * math.exp(retorno), 0.01)
        alto = max(apertura, cierre) * (1.0 + abs(rng.gauss(0.0, 0.006)))
        bajo = min(apertura, cierre) * (1.0 - min(abs(rng.gauss(0.0, 0.006)), 0.5))
        volumen = 1000.0 * math.exp(rng.gauss(0.0, 0.3))
        filas.append(
            (
                datetime(dia.year, dia.month, dia.day).isoformat(),
                f"{apertura:.6f}",
                f"{alto:.6f}",
                f"{bajo:.6f}",
                f"{cierre:.6f}",
                f"{volumen:.4f}",
            )
        )
        precio = cierre
    return filas


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--salida", required=True, type=Path, help="Ruta del CSV a escribir")
    parser.add_argument("--barras", type=int, default=1500, help="Número de velas diarias")
    parser.add_argument("--semilla", type=int, default=7, help="Semilla aleatoria")
    parser.add_argument(
        "--inicio",
        default=None,
        help=(
            "Fecha inicial AAAA-MM-DD (ej. 2021-01-01). Por defecto la serie termina hoy - 2 días, "
            "que es lo que necesitan las pruebas de humo; un inicio antiguo deja datos 'viejos'"
        ),
    )
    args = parser.parse_args()

    fin = datetime.now(UTC).date() - timedelta(days=2)
    inicio = date.fromisoformat(args.inicio) if args.inicio else None
    filas = generar(args.barras, args.semilla, inicio, fin)

    args.salida.parent.mkdir(parents=True, exist_ok=True)
    with args.salida.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["timestamp", "open", "high", "low", "close", "volume"])
        writer.writerows(filas)
    print(f"CSV sintético: {args.salida} ({len(filas)} velas, {filas[0][0]} -> {filas[-1][0]})")


if __name__ == "__main__":
    main()
