"""Causal technical indicators as Polars expressions.

Every expression at row t uses only rows <= t. Warm-up rows are null (``min_samples``)
so that no indicator emits a value before it has enough history.
"""
from __future__ import annotations

import polars as pl


def ema(column: str, span: int) -> pl.Expr:
    return pl.col(column).ewm_mean(span=span, adjust=False, min_samples=span)


def sma(column: str, window: int) -> pl.Expr:
    return pl.col(column).rolling_mean(window_size=window)


def rsi(column: str = "close", period: int = 14) -> pl.Expr:
    """Wilder RSI (alpha = 1/period)."""
    delta = pl.col(column).diff()
    gain = delta.clip(lower_bound=0).ewm_mean(alpha=1 / period, adjust=False, min_samples=period)
    loss = (-delta).clip(lower_bound=0).ewm_mean(alpha=1 / period, adjust=False, min_samples=period)
    return (
        pl.when(loss == 0).then(pl.lit(100.0))
        .otherwise(100 - 100 / (1 + gain / loss))
    )


def true_range() -> pl.Expr:
    prev_close = pl.col("close").shift(1)
    return pl.max_horizontal(
        pl.col("high") - pl.col("low"),
        (pl.col("high") - prev_close).abs(),
        (pl.col("low") - prev_close).abs(),
    )


def atr(period: int = 14) -> pl.Expr:
    return true_range().ewm_mean(alpha=1 / period, adjust=False, min_samples=period)


def donchian_high(window: int) -> pl.Expr:
    """Highest high of the previous ``window`` bars (excludes the current bar)."""
    return pl.col("high").rolling_max(window_size=window).shift(1)


def donchian_low(window: int) -> pl.Expr:
    return pl.col("low").rolling_min(window_size=window).shift(1)


def macd(column: str = "close", fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[pl.Expr, pl.Expr]:
    line = ema(column, fast) - ema(column, slow)
    return line, line.ewm_mean(span=signal, adjust=False, min_samples=signal)


def add_indicator_snapshot(frame: pl.DataFrame) -> pl.DataFrame:
    """Common indicators used for reporting the current market state."""
    macd_line, macd_signal = macd()
    return frame.sort("timestamp").with_columns(
        ema("close", 20).alias("ema_20"),
        ema("close", 50).alias("ema_50"),
        sma("close", 200).alias("sma_200"),
        rsi("close", 14).alias("rsi_14"),
        atr(14).alias("atr_14"),
        macd_line.alias("macd"),
        macd_signal.alias("macd_signal"),
    )


def log_return(column: str = "close") -> pl.Expr:
    return pl.col(column).log().diff()


def momentum(column: str, lookback: int) -> pl.Expr:
    """Trailing log return over ``lookback`` bars (time-series momentum), null during warm-up."""
    return pl.col(column).log() - pl.col(column).log().shift(lookback)


def realized_vol(column: str = "close", span: int = 21) -> pl.Expr:
    """Per-bar EWM volatility of log returns (not annualized)."""
    return log_return(column).ewm_std(span=span, adjust=False, min_samples=span)
