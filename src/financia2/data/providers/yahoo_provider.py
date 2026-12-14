from __future__ import annotations

import polars as pl


class YahooMarketDataProvider:
    """Yahoo Finance adapter. Treat data availability and adjustment policy explicitly."""

    def fetch_ohlcv(self, ticker: str, period: str = "2y", interval: str = "1d",
                    adjusted: bool = True) -> pl.DataFrame:
        """``adjusted=True`` back-adjusts OHLC for splits and dividends (required for backtests)."""
        try:
            import yfinance as yf
        except ImportError as exc:
            raise RuntimeError("Install provider dependencies: pip install -e '.[providers]'") from exc
        frame = yf.Ticker(ticker).history(period=period, interval=interval, auto_adjust=adjusted)
        if frame.empty:
            raise ValueError(f"No Yahoo Finance history returned for {ticker}")
        frame = frame.dropna(subset=["Open", "High", "Low", "Close"]).reset_index()
        date_col = "Datetime" if "Datetime" in frame.columns else "Date"
        timestamps = pl.Series(frame[date_col].tolist()).cast(pl.Datetime)
        timestamps = (timestamps.dt.convert_time_zone("UTC") if timestamps.dtype.time_zone
                      else timestamps.dt.replace_time_zone("UTC"))
        return pl.DataFrame({
            "timestamp": timestamps,
            "open": frame["Open"].astype(float).tolist(),
            "high": frame["High"].astype(float).tolist(),
            "low": frame["Low"].astype(float).tolist(),
            "close": frame["Close"].astype(float).tolist(),
            "volume": frame["Volume"].fillna(0).astype(float).tolist(),
        })
