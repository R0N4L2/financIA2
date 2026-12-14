from __future__ import annotations

import polars as pl


class CCXTMarketDataProvider:
    """Read-only market-data adapter. It never places orders."""

    def __init__(self, exchange_id: str = "binance", rate_limit: bool = True):
        try:
            import ccxt
        except ImportError as exc:
            raise RuntimeError("Install provider dependencies: pip install -e '.[providers]'") from exc
        exchange_class = getattr(ccxt, exchange_id, None)
        if exchange_class is None:
            raise ValueError(f"Unsupported CCXT exchange: {exchange_id}")
        self.exchange = exchange_class({"enableRateLimit": rate_limit})

    def fetch_ohlcv(self, symbol: str, timeframe: str = "1d", limit: int = 500) -> pl.DataFrame:
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        rows = self.exchange.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
        if not rows:
            raise ValueError(f"No OHLCV returned for {symbol}")
        return pl.DataFrame({
            "timestamp": pl.from_epoch([int(row[0]) for row in rows], time_unit="ms").dt.replace_time_zone("UTC"),
            "open": [float(row[1]) for row in rows],
            "high": [float(row[2]) for row in rows],
            "low": [float(row[3]) for row in rows],
            "close": [float(row[4]) for row in rows],
            "volume": [float(row[5]) for row in rows],
        })

    def fetch_ticker(self, symbol: str) -> dict:
        ticker = self.exchange.fetch_ticker(symbol)
        return {
            "symbol": ticker.get("symbol", symbol), "price": ticker.get("last"),
            "bid": ticker.get("bid"), "ask": ticker.get("ask"),
            "change_24h_pct": ticker.get("percentage"), "timestamp_ms": ticker.get("timestamp"),
        }
