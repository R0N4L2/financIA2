"""Data-quality steps applied between provider payloads and Silver."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import polars as pl

TIMEFRAME_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14_400, "1d": 86_400, "1w": 604_800}


def timeframe_delta(timeframe: str) -> timedelta:
    if timeframe not in TIMEFRAME_SECONDS:
        raise ValueError(f"Unsupported timeframe: {timeframe}")
    return timedelta(seconds=TIMEFRAME_SECONDS[timeframe])


def drop_incomplete_last_bar(frame: pl.DataFrame, timeframe: str, now: datetime | None = None) -> pl.DataFrame:
    """Remove a bar that has not closed yet (exchanges return the live candle).

    A bar stamped at its open time t is complete only once now >= t + timeframe.
    Using an unfinished candle would leak a price that does not exist yet at decision time.
    """
    if frame.is_empty():
        return frame
    now = (now or datetime.now(UTC)).astimezone(UTC)
    cutoff = now - timeframe_delta(timeframe)
    return frame.filter(pl.col("timestamp") <= cutoff)


def reconcile_ohlc_rounding(frame: pl.DataFrame, rel_tol: float = 1e-4) -> pl.DataFrame:
    """Fix tiny high/low inconsistencies created by price adjustment rounding.

    Violations larger than ``rel_tol`` are left untouched so ``validate_ohlcv`` rejects them.
    """
    hi = pl.max_horizontal("open", "close")
    lo = pl.min_horizontal("open", "close")
    return frame.with_columns(
        pl.when((pl.col("high") < hi) & ((hi - pl.col("high")) / hi <= rel_tol)).then(hi)
        .otherwise(pl.col("high")).alias("high"),
        pl.when((pl.col("low") > lo) & ((pl.col("low") - lo) / lo <= rel_tol)).then(lo)
        .otherwise(pl.col("low")).alias("low"),
    )


@dataclass(frozen=True)
class QualityReport:
    rows: int
    first: str
    last: str
    largest_gap_bars: float
    last_bar_age_bars: float
    stale: bool

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def quality_report(
    frame: pl.DataFrame, timeframe: str, *, now: datetime | None = None, max_age_bars: float = 4.0,
) -> QualityReport:
    """Gaps and freshness. Daily equities skip weekends/holidays, hence a 4-bar default."""
    step = timeframe_delta(timeframe).total_seconds()
    ts = frame.sort("timestamp").get_column("timestamp")
    gaps = ts.diff().dt.total_seconds().drop_nulls()
    largest = float(gaps.max() / step) if gaps.len() else 0.0
    now = (now or datetime.now(UTC)).astimezone(UTC)
    age = (now - ts[-1]).total_seconds() / step - 1  # bars elapsed since the last close
    return QualityReport(
        rows=frame.height, first=str(ts[0]), last=str(ts[-1]),
        largest_gap_bars=round(largest, 2), last_bar_age_bars=round(age, 2),
        stale=age > max_age_bars,
    )
