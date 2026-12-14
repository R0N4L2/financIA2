"""Descarga un snapshot de datos públicos (solo lectura) para investigación reproducible.

Uso: python scripts/research/download_snapshot.py DIRECTORIO
Guarda un Parquet validado por símbolo y un manifest.json con fuente, rango y nº de velas.
"""
from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from financia2.data.providers.ccxt_provider import CCXTMarketDataProvider
from financia2.data.providers.yahoo_provider import YahooMarketDataProvider
from financia2.signals.service import prepare_frame

EQUITIES = ["SPY", "QQQ", "IWM", "EFA", "EEM", "TLT", "IEF", "GLD", "AAPL", "MSFT", "TSLA"]
CRYPTO = ["BTC/USD", "ETH/USD", "SOL/USD", "LTC/USD"]


def main(out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, dict] = {}
    for symbol in EQUITIES + CRYPTO:
        try:
            if "/" in symbol:
                raw = CCXTMarketDataProvider("coinbase").fetch_ohlcv_history(symbol, "1d", bars=4500)
                source = "ccxt:coinbase"
            else:
                raw = YahooMarketDataProvider().fetch_ohlcv(symbol, period="max", interval="1d", adjusted=True)
                source = "yahoo:adjusted"
            frame = prepare_frame(raw, "1d")
            name = symbol.replace("/", "-")
            frame.write_parquet(out / f"{name}.parquet")
            manifest[symbol] = {"file": f"{name}.parquet", "source": source, "bars": frame.height,
                                "start": str(frame["timestamp"][0]), "end": str(frame["timestamp"][-1])}
            print(symbol, manifest[symbol])
        except Exception as exc:  # report and continue with the rest
            manifest[symbol] = {"error": repr(exc)[:300]}
            print(symbol, "ERROR", exc)
    manifest["_generated_at_utc"] = {"value": datetime.now(UTC).isoformat()}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1] if len(sys.argv) > 1 else "data/research/snapshot")))
