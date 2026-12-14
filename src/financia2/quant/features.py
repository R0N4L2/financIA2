from __future__ import annotations

import polars as pl


def add_price_features(frame: pl.DataFrame) -> pl.DataFrame:
    """Causal price features. Call only after sorting and validating timestamps."""
    lf = frame.sort("timestamp").lazy()
    lf = lf.with_columns([
        (pl.col("close") / pl.col("close").shift(1) - 1).alias("ret_1"),
        (pl.col("close") / pl.col("close").shift(1)).log().alias("log_ret_1"),
        pl.col("close").ewm_mean(span=20, adjust=False).alias("ema_20"),
        pl.col("close").ewm_mean(span=50, adjust=False).alias("ema_50"),
        pl.col("close").pct_change().rolling_std(window_size=14).alias("volatility_14"),
    ])
    lf = lf.with_columns((pl.col("close") - pl.col("close").shift(1)).alias("delta"))
    lf = lf.with_columns([
        pl.col("delta").clip(lower_bound=0).ewm_mean(alpha=1/14, adjust=False).alias("avg_gain_14"),
        (-pl.col("delta").clip(upper_bound=0)).ewm_mean(alpha=1/14, adjust=False).alias("avg_loss_14"),
    ])
    lf = lf.with_columns(
        (100 - 100 / (1 + pl.col("avg_gain_14") / pl.col("avg_loss_14").replace(0, None))).alias("rsi_14")
    )
    return lf.drop(["delta", "avg_gain_14", "avg_loss_14"]).collect()
