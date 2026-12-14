from __future__ import annotations

import polars as pl

OHLCV_REQUIRED = ["timestamp", "open", "high", "low", "close", "volume"]


def validate_ohlcv(frame: pl.DataFrame) -> pl.DataFrame:
    missing = sorted(set(OHLCV_REQUIRED) - set(frame.columns))
    if missing:
        raise ValueError(f"Missing OHLCV columns: {missing}")
    if frame.is_empty():
        raise ValueError("OHLCV dataset is empty")
    out = frame.with_columns(
        pl.col("open", "high", "low", "close", "volume").cast(pl.Float64, strict=True)
    )
    if out.select(pl.any_horizontal(pl.col("open", "high", "low", "close", "volume").is_null()).any()).item():
        raise ValueError("OHLCV contains null numeric values")
    invalid = out.filter(
        (pl.col("open") <= 0) | (pl.col("high") <= 0) | (pl.col("low") <= 0) |
        (pl.col("close") <= 0) | (pl.col("volume") < 0) |
        (pl.col("high") < pl.max_horizontal("open", "close", "low")) |
        (pl.col("low") > pl.min_horizontal("open", "close", "high"))
    )
    if invalid.height:
        raise ValueError(f"Found {invalid.height} invalid OHLCV rows")
    if out.select(pl.col("timestamp").is_duplicated().sum()).item() > 0:
        raise ValueError("Duplicate timestamps detected")
    return out.sort("timestamp")
