"""Rule-based, deterministic strategies.

A strategy turns OHLCV into ``bias`` in {-1, 0, 1} decided at the *close* of bar t using
only data <= t (1 = alcista / call, -1 = bajista / put, 0 = neutral). The spot backtest
holds a long position when bias == 1 and stays flat otherwise; shorting is disabled
by the risk policy, so a bearish bias means "exit / do not buy", never "sell short".
"""
from __future__ import annotations

import itertools
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import polars as pl

from financia2.quant.indicators import donchian_high, donchian_low, ema, rsi, sma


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


def buy_and_hold(frame: pl.DataFrame) -> np.ndarray:
    return np.ones(frame.height, dtype=np.int8)


@dataclass(frozen=True)
class StrategySpec:
    name: str
    label: str
    func: Callable[..., np.ndarray]
    grid: dict[str, list[Any]] = field(default_factory=dict)
    constraint: Callable[[dict[str, Any]], bool] = lambda params: True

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
    )
}

BENCHMARK = StrategySpec("buy_and_hold", "Comprar y mantener", buy_and_hold)


def all_candidates(names: list[str] | None = None) -> list[tuple[StrategySpec, dict[str, Any]]]:
    selected = [STRATEGIES[n] for n in (names or list(STRATEGIES))]
    return [(spec, params) for spec in selected for params in spec.candidates()]
