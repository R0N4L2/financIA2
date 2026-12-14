"""Walk-forward model selection with an untouched final holdout.

1. The last ``holdout_fraction`` of bars is never used for selection.
2. On the development part, each fold picks the best candidate by *train* Sharpe and
   trades it on the following test window; test windows are concatenated (OOS curve).
3. The candidate chosen on the whole development set is evaluated once on the holdout.
4. Validation requires out-of-sample evidence, not in-sample Sharpe.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import polars as pl

from financia2.quant.backtest import (
    CostModel,
    bar_returns,
    compute_metrics,
    deflated_sharpe,
    positions_from_bias,
)
from financia2.quant.strategies import BENCHMARK, StrategySpec, all_candidates
from financia2.quant.validation import walk_forward_splits


def _num(value: Any, default: float = -math.inf) -> float:
    """Missing/undefined metrics (None or NaN) never pass a gate."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return default
    return float(value)


@dataclass(frozen=True)
class PromotionCriteria:
    """Deterministic gate. A signal is VALIDADA only if every rule holds."""
    min_oos_psr: float = 0.90
    min_oos_sharpe: float = 0.30
    min_holdout_sharpe: float = 0.0
    min_oos_trades: int = 5
    max_drawdown_ratio_vs_benchmark: float = 1.0  # strategy DD must not exceed buy & hold DD

    def evaluate(self, oos: dict, oos_bench: dict, holdout: dict) -> list[str]:
        failures: list[str] = []
        if not _num(oos.get("psr")) >= self.min_oos_psr:
            failures.append(f"PSR fuera de muestra < {self.min_oos_psr:.2f}")
        if not _num(oos.get("sharpe")) >= self.min_oos_sharpe:
            failures.append(f"Sharpe fuera de muestra < {self.min_oos_sharpe:.2f}")
        if not _num(holdout.get("sharpe")) > self.min_holdout_sharpe:
            failures.append("Sharpe en el tramo final reservado (holdout) <= 0")
        if oos.get("trades", 0) < self.min_oos_trades:
            failures.append(f"Menos de {self.min_oos_trades} operaciones fuera de muestra")
        bench_dd = abs(_num(oos_bench.get("max_drawdown"), 0.0))
        if bench_dd and abs(_num(oos.get("max_drawdown"), 0.0)) > bench_dd * self.max_drawdown_ratio_vs_benchmark:
            failures.append("Caída máxima peor que comprar y mantener")
        return failures


@dataclass
class Candidate:
    spec: StrategySpec
    params: dict[str, Any]
    held: np.ndarray
    returns: np.ndarray

    @property
    def key(self) -> str:
        args = ",".join(f"{k}={v}" for k, v in self.params.items())
        return f"{self.spec.name}({args})"


MAX_EQUITY_POINTS = 300


def _iso(ts: Any, daily: bool) -> str:
    return ts.date().isoformat() if daily else ts.isoformat()


@dataclass
class EquityCurve:
    """Out-of-sample equity: concatenated walk-forward test windows followed by the holdout window.

    ``timestamps[0]`` is the bar just before the first OOS bar (equity 1.0, nothing traded yet);
    ``timestamps[i]`` for i >= 1 is the bar whose net return produced ``strategy[i]``.
    """
    timestamps: list[Any]
    strategy_returns: np.ndarray
    benchmark_returns: np.ndarray
    holdout_index: int  # index into timestamps of the first holdout bar

    def curves(self) -> tuple[np.ndarray, np.ndarray]:
        strat = np.concatenate(([1.0], np.cumprod(1.0 + self.strategy_returns)))
        bench = np.concatenate(([1.0], np.cumprod(1.0 + self.benchmark_returns)))
        return strat, bench

    def to_dict(self, max_points: int = MAX_EQUITY_POINTS, digits: int = 6) -> dict[str, Any]:
        strat, bench = self.curves()
        n = len(self.timestamps)
        keep = {0, n - 1, self.holdout_index}
        keep.update(int(i) for i in np.round(np.linspace(0, n - 1, max(2, max_points - 1))))
        idx = sorted(keep)
        daily = all(t.hour == 0 and t.minute == 0 and t.second == 0 for t in self.timestamps)

        def clean(values: np.ndarray) -> list[float | None]:
            return [round(float(values[i]), digits) if math.isfinite(values[i]) else None for i in idx]

        return {
            "dates": [_iso(self.timestamps[i], daily) for i in idx],
            "strategy": clean(strat),
            "benchmark": clean(bench),
            "holdout_start": _iso(self.timestamps[self.holdout_index], daily),
        }


@dataclass
class WalkForwardResult:
    folds: list[dict[str, Any]]
    oos: dict[str, Any]
    oos_benchmark: dict[str, Any]
    holdout: dict[str, Any]
    holdout_benchmark: dict[str, Any]
    selected_for_holdout: str
    live_candidate: Candidate
    n_trials: int
    deflated_sharpe_oos: float | None
    failures: list[str] = field(default_factory=list)
    equity: EquityCurve | None = None

    @property
    def validated(self) -> bool:
        return not self.failures

    def summary(self) -> dict[str, Any]:
        return {
            "validated": self.validated,
            "failures": self.failures,
            "n_trials": self.n_trials,
            "deflated_sharpe_oos": self.deflated_sharpe_oos,
            "selected_for_holdout": self.selected_for_holdout,
            "live_strategy": self.live_candidate.key,
            "oos": self.oos,
            "oos_benchmark": self.oos_benchmark,
            "holdout": self.holdout,
            "holdout_benchmark": self.holdout_benchmark,
            "folds": self.folds,
            "equity": self.equity.to_dict() if self.equity is not None else None,
        }


def _sharpe(returns: np.ndarray) -> float:
    std = returns.std(ddof=1) if returns.size > 1 else 0.0
    return float(returns.mean() / std) if std > 0 else -math.inf


def _best(cands: list[Candidate], start: int, end: int) -> Candidate:
    # Ties resolved by candidate order, which is deterministic.
    return max(cands, key=lambda c: _sharpe(c.returns[start:end]))


def run_walk_forward(
    frame: pl.DataFrame,
    *,
    bars_per_year: int,
    costs: CostModel,
    train_bars: int,
    test_bars: int,
    holdout_fraction: float = 0.15,
    strategies: list[str] | None = None,
    criteria: PromotionCriteria | None = None,
) -> WalkForwardResult:
    data = frame.sort("timestamp")
    n = data.height
    holdout_start = int(n * (1 - holdout_fraction))
    if holdout_start < train_bars + test_bars:
        raise ValueError(
            f"Datos insuficientes: {n} barras; se necesitan al menos "
            f"{math.ceil((train_bars + test_bars) / (1 - holdout_fraction))} para un fold y el holdout"
        )
    open_ = data.get_column("open").to_numpy()
    close = data.get_column("close").to_numpy()

    def build(spec: StrategySpec, params: dict[str, Any]) -> Candidate:
        held = positions_from_bias(spec.bias(data, params))
        return Candidate(spec, params, held, bar_returns(open_, close, held, costs))

    cands = [build(spec, params) for spec, params in all_candidates(strategies)]
    bench = build(BENCHMARK, {})

    folds_meta: list[dict[str, Any]] = []
    oos_r: list[np.ndarray] = []
    oos_h: list[np.ndarray] = []
    bench_r: list[np.ndarray] = []
    bench_h: list[np.ndarray] = []
    oos_idx: list[np.ndarray] = []
    for split in walk_forward_splits(holdout_start, train_bars, test_bars):
        train_start = max(0, split.train_end - train_bars)  # rolling window
        best = _best(cands, train_start, split.train_end)
        sl = slice(split.test_start, split.test_end)
        oos_r.append(best.returns[sl]); oos_h.append(best.held[sl])  # noqa: E702
        bench_r.append(bench.returns[sl]); bench_h.append(bench.held[sl])  # noqa: E702
        oos_idx.append(np.arange(split.test_start, split.test_end))
        test_m = compute_metrics(best.returns[sl], best.held[sl], bars_per_year)
        folds_meta.append({
            "train_start": str(data["timestamp"][train_start]),
            "test_start": str(data["timestamp"][split.test_start]),
            "test_end": str(data["timestamp"][split.test_end - 1]),
            "selected": best.key,
            "test_sharpe": test_m.to_dict()["sharpe"],
            "test_return": test_m.total_return,
        })

    oos_returns = np.concatenate(oos_r)
    oos = compute_metrics(oos_returns, np.concatenate(oos_h), bars_per_year).to_dict()
    oos_bench = compute_metrics(np.concatenate(bench_r), np.concatenate(bench_h), bars_per_year).to_dict()

    dev_start = max(0, holdout_start - train_bars)
    chosen = _best(cands, dev_start, holdout_start)
    hs = slice(holdout_start, n)
    holdout = compute_metrics(chosen.returns[hs], chosen.held[hs], bars_per_year).to_dict()
    holdout_bench = compute_metrics(bench.returns[hs], bench.held[hs], bars_per_year).to_dict()

    # Live signal: re-select on the most recent train window (all data now known).
    live = _best(cands, max(0, n - train_bars), n)

    timestamps = data.get_column("timestamp").to_list()
    curve_idx = np.concatenate([*oos_idx, np.arange(holdout_start, n)])
    oos_bars = sum(len(a) for a in oos_idx)
    equity = EquityCurve(
        timestamps=[timestamps[curve_idx[0] - 1]] + [timestamps[i] for i in curve_idx],
        strategy_returns=np.concatenate([oos_returns, chosen.returns[hs]]),
        benchmark_returns=np.concatenate([*bench_r, bench.returns[hs]]),
        holdout_index=oos_bars + 1,
    )

    trial_sharpes = [_sharpe(c.returns[:holdout_start]) for c in cands]
    dsr = deflated_sharpe(oos_returns, trial_sharpes)
    result = WalkForwardResult(
        folds=folds_meta, oos=oos, oos_benchmark=oos_bench, holdout=holdout,
        holdout_benchmark=holdout_bench, selected_for_holdout=chosen.key, live_candidate=live,
        n_trials=len(cands), deflated_sharpe_oos=None if math.isnan(dsr) else dsr, equity=equity,
    )
    result.failures = (criteria or PromotionCriteria()).evaluate(oos, oos_bench, holdout)
    stability = Counter(f["selected"] for f in folds_meta).most_common(1)[0]
    result.oos["most_selected"] = {"strategy": stability[0], "folds": stability[1], "of": len(folds_meta)}
    return result
