from __future__ import annotations

import polars as pl


class CCXTMarketDataProvider:
    """Read-only market-data adapter. It never places orders."""

    def __init__(self, exchange_id: str = "binance", rate_limit: bool = True, exchange: object | None = None):
        if exchange is not None:  # dependency injection for tests
            self.exchange = exchange
            return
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
        return self._to_frame(rows)

    def fetch_ohlcv_history(self, symbol: str, timeframe: str = "1d", bars: int = 2500,
                            page_limit: int = 1000, max_pages: int = 20) -> pl.DataFrame:
        """Paginate forward from ``bars`` bars ago. Read-only public endpoint."""
        if bars <= 0:
            raise ValueError("bars must be positive")
        step_ms = int(self.exchange.parse_timeframe(timeframe) * 1000)
        since = self.exchange.milliseconds() - bars * step_ms
        rows: list[list] = []
        empty_skips = 0
        skip_ms = 300 * step_ms  # smallest common page cap, so no listed bar is jumped over
        for _ in range(max_pages + 40):
            page = self.exchange.fetch_ohlcv(symbol, timeframe=timeframe, since=since, limit=page_limit)
            if not page:
                # Some venues (e.g. Coinbase) return nothing for windows before the listing date:
                # skip ahead one page window instead of giving up.
                since += skip_ms
                empty_skips += 1
                if since > self.exchange.milliseconds() or empty_skips > 40:
                    break
                continue
            rows.extend(page)
            next_since = int(page[-1][0]) + step_ms
            if next_since <= since or len(page) < 2:
                break
            since = next_since
            if since > self.exchange.milliseconds():
                break
        if not rows:
            raise ValueError(f"No OHLCV returned for {symbol}")
        frame = self._to_frame(rows)
        return frame.unique(subset=["timestamp"], keep="last").sort("timestamp")

    @staticmethod
    def _to_frame(rows: list[list]) -> pl.DataFrame:
        return pl.DataFrame({
            "timestamp": pl.from_epoch([int(row[0]) for row in rows], time_unit="ms").dt.replace_time_zone("UTC"),
            "open": [float(row[1]) for row in rows],
            "high": [float(row[2]) for row in rows],
            "low": [float(row[3]) for row in rows],
            "close": [float(row[4]) for row in rows],
            "volume": [float(row[5] or 0) for row in rows],
        })

    def fetch_ticker(self, symbol: str) -> dict:
        ticker = self.exchange.fetch_ticker(symbol)
        return {
            "symbol": ticker.get("symbol", symbol), "price": ticker.get("last"),
            "bid": ticker.get("bid"), "ask": ticker.get("ask"),
            "change_24h_pct": ticker.get("percentage"), "timestamp_ms": ticker.get("timestamp"),
        }
