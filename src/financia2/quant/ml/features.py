"""Causal feature matrix, forward labels and purged training windows.

Rules (see CLAUDE.md, section 7):
- Feature row t uses only OHLCV rows <= t (Polars rolling/EWM expressions, warm-up = NaN).
- No global scaling here: models standardize with the statistics of each training window.
- A label for row i is the sign of ``close[i + h] / close[i] - 1``; it is only *known* at
  bar ``i + h``. At a fit made at the close of bar T a row is usable only if
  ``i + h + embargo <= T`` (purging + embargo, López de Prado 2018, ch. 7).
"""
from __future__ import annotations

import numpy as np
import polars as pl

from financia2.quant.indicators import log_return, momentum, realized_vol, rsi, sma

FEATURE_NAMES: tuple[str, ...] = (
    "ret_1", "ret_5", "ret_21", "ret_63", "vol_21", "vol_63", "vol_ratio",
    "dist_sma50", "dist_sma200", "rsi_14", "drawdown_252",
)


def causal_features(frame: pl.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(X, valid)``: float matrix (n, len(FEATURE_NAMES)) and rows with all features finite."""
    vol21 = realized_vol("close", 21)
    vol63 = realized_vol("close", 63)
    log_close = pl.col("close").log()
    exprs = [
        log_return("close").alias("ret_1"),
        momentum("close", 5).alias("ret_5"),
        momentum("close", 21).alias("ret_21"),
        momentum("close", 63).alias("ret_63"),
        vol21.alias("vol_21"),
        vol63.alias("vol_63"),
        (vol21 / vol63).alias("vol_ratio"),
        ((log_close - sma("close", 50).log()) / vol21).alias("dist_sma50"),
        ((log_close - sma("close", 200).log()) / vol21).alias("dist_sma200"),
        ((rsi("close", 14) - 50.0) / 50.0).alias("rsi_14"),
        (pl.col("close") / pl.col("close").rolling_max(window_size=252) - 1.0).alias("drawdown_252"),
    ]
    out = frame.lazy().select([e.cast(pl.Float64) for e in exprs]).collect()
    x = out.select(FEATURE_NAMES).fill_null(np.nan).to_numpy().astype(np.float64)
    x[~np.isfinite(x)] = np.nan
    return x, np.isfinite(x).all(axis=1)


def forward_up_label(close: np.ndarray, horizon: int) -> np.ndarray:
    """1.0 if close[i + h] > close[i], 0.0 otherwise, NaN for the last ``h`` rows (unknown)."""
    close = np.asarray(close, dtype=np.float64)
    out = np.full(close.shape, np.nan)
    if horizon < len(close):
        out[:-horizon] = (close[horizon:] > close[:-horizon]).astype(np.float64)
    return out


def training_indices(fit_at: int, horizon: int, embargo: int, window: int, usable: np.ndarray) -> np.ndarray:
    """Rows usable to fit at the close of bar ``fit_at``: labels fully known, purged and embargoed.

    Row i qualifies iff ``i + horizon + embargo <= fit_at``, it is inside the trailing ``window``
    and ``usable[i]`` (finite features). The returned indices never depend on rows > ``fit_at``.
    """
    last = fit_at - horizon - embargo
    if last < 0:
        return np.empty(0, dtype=np.int64)
    first = max(0, last - window + 1)
    idx = np.arange(first, last + 1, dtype=np.int64)
    return idx[usable[first:last + 1]]
