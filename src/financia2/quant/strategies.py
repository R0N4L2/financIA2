"""Rule-based, deterministic strategies.

A strategy turns OHLCV into ``bias`` decided at the *close* of bar t using only data <= t.
Timing families return {-1, 0, 1} (1 = alcista / call, -1 = bajista / put, 0 = neutral).
Risk-managed families return a target exposure in [0, 1] (e.g. 0.5 = half position).
The spot backtest is long-only and unlevered: shorting is disabled by the risk policy, so a
bearish bias means "exit / do not buy", never "sell short".

Families added for robustness (pre-registered, literature-based, deliberately small grids so
that the number of trials stays low; see docs/quant/STRATEGY_RESEARCH.md):
- ``tsmom``: time-series momentum (Moskowitz, Ooi & Pedersen, 2012).
- ``trend_ensemble``: average of several trend rules, no single "best" lookback.
- ``vol_managed_trend`` / ``vol_managed_hold``: volatility-managed exposure
  (Moreira & Muir, 2017; Harvey et al., 2018).
- ``regime_trend``: trend filter that also stands aside in extreme-volatility regimes.
- ``cross_asset_riskoff``: own trend gated by a reference market (BTC for crypto, SPY for
  equities): risk-off when the reference is below its long-term average.
"""
from __future__ import annotations

import importlib.util
import itertools
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import polars as pl

from financia2.quant.indicators import donchian_high, donchian_low, ema, momentum, realized_vol, rsi, sma
from financia2.quant.ml.models import bayes_trend, hmm_regime, ml_gbm, ml_logistic

REFERENCE_COLUMN = "ref_close"
EXPOSURE_STEP = 0.25  # quantize managed exposure to limit turnover from tiny rebalances


def _stateful(frame: pl.DataFrame, enter: pl.Expr, leave: pl.Expr) -> np.ndarray:
    """Latch enter/exit events into a persistent state (1 long, -1 out); warm-up -> 0."""
    events = frame.select(
        pl.when(enter).then(pl.lit(1)).when(leave).then(pl.lit(-1)).otherwise(None).alias("e")
    ).get_column("e")
    return events.forward_fill().fill_null(0).to_numpy().astype(np.int8)


def ema_cross(frame: pl.DataFrame, fast: int, slow: int) -> np.ndarray:
    out = frame.select((ema("close", fast) - ema("close", slow)).alias("spread")).get_column("spread")
    return np.sign(out.fill_null(0).fill_nan(0).to_numpy()).astype(np.int8)


def donchian_breakout(frame: pl.DataFrame, entry: int, exit: int) -> np.ndarray:
    return _stateful(frame, pl.col("close") > donchian_high(entry), pl.col("close") < donchian_low(exit))


def rsi_reversion(frame: pl.DataFrame, lower: int, upper: int, trend_filter: int) -> np.ndarray:
    """Buy oversold dips only above a long-term average; exit when RSI recovers."""
    value = rsi("close", 14)
    trend_ok = pl.col("close") > sma("close", trend_filter)
    return _stateful(frame, (value < lower) & trend_ok, (value > upper) | ~trend_ok)


def _to_numpy(frame: pl.DataFrame, expr: pl.Expr) -> np.ndarray:
    return frame.select(expr.alias("v")).get_column("v").cast(pl.Float64).fill_nan(None).to_numpy()


def _quantize(exposure: np.ndarray) -> np.ndarray:
    clean = np.clip(np.nan_to_num(exposure, nan=0.0), 0.0, 1.0)
    return np.floor(clean / EXPOSURE_STEP + 1e-9) * EXPOSURE_STEP


def tsmom(frame: pl.DataFrame, lookback: int) -> np.ndarray:
    """Long when the trailing ``lookback``-bar return is positive, flat otherwise."""
    value = _to_numpy(frame, momentum("close", lookback))
    return np.where(np.isnan(value), 0, np.sign(value)).astype(np.int8)


ENSEMBLE_SMA = (50, 100, 200)
ENSEMBLE_MOM = (63, 126, 252)


def _trend_score(frame: pl.DataFrame, column: str = "close") -> np.ndarray:
    """Share of 6 trend votes (3 moving averages, 3 momentum lookbacks) that are bullish.

    Votes still in warm-up count as not bullish, so the score is causal and in [0, 1].
    """
    votes = [pl.col(column) > sma(column, w) for w in ENSEMBLE_SMA]
    votes += [momentum(column, lb) > 0 for lb in ENSEMBLE_MOM]
    score = frame.select(
        pl.sum_horizontal([v.fill_null(False).cast(pl.Float64) for v in votes]).alias("s")
    ).get_column("s").to_numpy()
    return score / len(votes)


def trend_ensemble(frame: pl.DataFrame) -> np.ndarray:
    return _quantize(_trend_score(frame))


def _vol_scale(frame: pl.DataFrame, span: int, baseline: int) -> np.ndarray:
    """min(1, typical vol / current vol): cut exposure when volatility is above its own norm.

    The "typical" level is the rolling median of past realized vol (``baseline`` bars), so the
    rule adapts to each asset (crypto vs ETF) without a hand-picked annual target.
    """
    vol = realized_vol("close", span)
    typical = vol.rolling_median(window_size=baseline)
    ratio = _to_numpy(frame, typical / vol)
    return np.where(np.isnan(ratio), 0.0, np.minimum(1.0, ratio))


def vol_managed_trend(frame: pl.DataFrame, signal: str) -> np.ndarray:
    base = _trend_score(frame) if signal == "ensemble" else (tsmom(frame, 252) > 0).astype(np.float64)
    return _quantize(base * _vol_scale(frame, 21, 504))


def vol_managed_hold(frame: pl.DataFrame) -> np.ndarray:
    return _quantize(_vol_scale(frame, 21, 504))


def regime_trend(frame: pl.DataFrame, trend: int, vol_quantile: float) -> np.ndarray:
    """Long above SMA(trend) unless short-term vol is in the top tail of the last 3 years."""
    vol = realized_vol("close", 21)
    calm = vol <= vol.rolling_quantile(quantile=vol_quantile, window_size=756)
    signal = (pl.col("close") > sma("close", trend)) & calm
    out = _to_numpy(frame, signal.cast(pl.Float64))
    return np.where(out == 1.0, 1, 0).astype(np.int8)


def cross_asset_riskoff(frame: pl.DataFrame, reference_trend: int) -> np.ndarray:
    """Own trend-ensemble exposure, switched off when the reference market is below SMA."""
    if REFERENCE_COLUMN not in frame.columns:
        raise ValueError("cross_asset_riskoff necesita la columna de referencia 'ref_close'")
    risk_on = _to_numpy(frame, (pl.col(REFERENCE_COLUMN) > sma(REFERENCE_COLUMN, reference_trend))
                        .cast(pl.Float64))
    return _quantize(_trend_score(frame) * np.where(risk_on == 1.0, 1.0, 0.0))


def buy_and_hold(frame: pl.DataFrame) -> np.ndarray:
    return np.ones(frame.height, dtype=np.int8)


@dataclass(frozen=True)
class StrategySpec:
    name: str
    label: str
    func: Callable[..., np.ndarray]
    grid: dict[str, list[Any]] = field(default_factory=dict)
    constraint: Callable[[dict[str, Any]], bool] = lambda params: True
    family: str = "timing"  # "timing" (PR 3 baseline), "robust" (risk-managed) or "ml" (models)
    requires: tuple[str, ...] = ()
    optional_module: str | None = None  # e.g. "sklearn": skipped when not installed

    def available(self, frame: pl.DataFrame) -> bool:
        if self.optional_module is not None and importlib.util.find_spec(self.optional_module) is None:
            return False
        return all(column in frame.columns for column in self.requires)

    def candidates(self) -> Iterator[dict[str, Any]]:
        keys = list(self.grid)
        for values in itertools.product(*(self.grid[k] for k in keys)):
            params = dict(zip(keys, values, strict=True))
            if self.constraint(params):
                yield params

    def bias(self, frame: pl.DataFrame, params: dict[str, Any]) -> np.ndarray:
        return self.func(frame, **params)


STRATEGIES: dict[str, StrategySpec] = {
    spec.name: spec for spec in (
        StrategySpec(
            "ema_cross", "Cruce de medias exponenciales", ema_cross,
            {"fast": [10, 20, 30], "slow": [50, 100, 200]},
            lambda p: p["fast"] < p["slow"],
        ),
        StrategySpec(
            "donchian_breakout", "Ruptura de canal Donchian", donchian_breakout,
            {"entry": [20, 55], "exit": [10, 20]},
            lambda p: p["exit"] < p["entry"],
        ),
        StrategySpec(
            "rsi_reversion", "Reversión RSI con filtro de tendencia", rsi_reversion,
            {"lower": [25, 30, 35], "upper": [55, 65], "trend_filter": [100, 200]},
        ),
        StrategySpec(
            "tsmom", "Momentum de serie temporal", tsmom,
            {"lookback": [63, 126, 252]}, family="robust",
        ),
        StrategySpec(
            "trend_ensemble", "Conjunto de tendencias (6 votos)", trend_ensemble, family="robust",
        ),
        StrategySpec(
            "vol_managed_trend", "Tendencia con control de volatilidad", vol_managed_trend,
            {"signal": ["ensemble", "tsmom252"]}, family="robust",
        ),
        StrategySpec(
            "vol_managed_hold", "Inversión con control de volatilidad", vol_managed_hold, family="robust",
        ),
        StrategySpec(
            "regime_trend", "Tendencia con filtro de régimen de volatilidad", regime_trend,
            {"trend": [100, 200], "vol_quantile": [0.8, 0.9]}, family="robust",
        ),
        StrategySpec(
            "cross_asset_riskoff", "Tendencia con filtro risk-off del mercado de referencia",
            cross_asset_riskoff, {"reference_trend": [100, 200]}, family="robust",
            requires=(REFERENCE_COLUMN,),
        ),
        StrategySpec(
            "ml_logistic", "Regresión logística regularizada (ML)", ml_logistic,
            {"horizon": [5, 21]}, family="ml",
        ),
        StrategySpec(
            "ml_gbm", "Gradient boosting conservador (ML)", ml_gbm,
            {"horizon": [5, 21]}, family="ml", optional_module="sklearn",
        ),
        StrategySpec(
            "hmm_regime", "Régimen de mercado por HMM (filtrado causal)", hmm_regime,
            {"n_states": [2, 3]}, family="ml",
        ),
        StrategySpec(
            "bayes_trend", "Tendencia bayesiana con incertidumbre posterior", bayes_trend, family="ml",
        ),
    )
}

UNIVERSES: dict[str, list[str]] = {
    "timing": [n for n, s in STRATEGIES.items() if s.family == "timing"],
    "robust": [n for n, s in STRATEGIES.items() if s.family == "robust"],
    "ml": [n for n, s in STRATEGIES.items() if s.family == "ml"],
    "all": list(STRATEGIES),
}

BENCHMARK = StrategySpec("buy_and_hold", "Comprar y mantener", buy_and_hold)


def all_candidates(
    names: list[str] | None = None, frame: pl.DataFrame | None = None,
) -> list[tuple[StrategySpec, dict[str, Any]]]:
    """Candidates in deterministic order; families whose required columns are missing are skipped."""
    selected = [STRATEGIES[n] for n in (names or list(STRATEGIES))]
    if frame is not None:
        selected = [spec for spec in selected if spec.available(frame)]
    return [(spec, params) for spec in selected for params in spec.candidates()]
