"""Walk-forward model selection with an untouched final holdout.

1. The last ``holdout_fraction`` of bars is never used for selection.
2. On the development part, each fold picks the best candidate by *train* Sharpe and
   trades it on the following test window; test windows are concatenated (OOS curve).
3. The candidate chosen on the whole development set is evaluated once on the holdout.
4. Validation requires out-of-sample evidence, not in-sample Sharpe.
5. Multiple testing: the OOS Sharpe is deflated against the best Sharpe expected by luck from
   the *effective* number of candidates tried (correlated variants count less than one each).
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
    effective_trials,
    positions_from_bias,
)
from financia2.quant.strategies import BENCHMARK, UNIVERSES, StrategySpec, all_candidates
from financia2.quant.validation import walk_forward_splits

# Live signals select among the "robust" families. This choice was made AFTER comparing the
# timing / robust / ml / all universes on real data (docs/quant/STRATEGY_RESEARCH.md), so the
# alternative selection procedures are charged as extra trials in the deflated Sharpe.
DEFAULT_UNIVERSE = "robust"
EXTRA_SELECTION_PROCEDURES = 3


def _num(value: Any, default: float = -math.inf) -> float:
    """Missing/undefined metrics (None or NaN) never pass a gate."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return default
    return float(value)


@dataclass(frozen=True)
class PromotionCriteria:
    """Deterministic gate. A signal is VALIDADA only if every rule holds."""
    min_oos_psr: float = 0.90
    min_oos_dsr: float = 0.90  # PSR deflated for the effective number of candidates tried
    min_oos_sharpe: float = 0.30
    min_holdout_sharpe: float = 0.0
    min_oos_trades: int = 5
    max_drawdown_ratio_vs_benchmark: float = 1.0  # strategy DD must not exceed buy & hold DD

    def evaluate(self, oos: dict, oos_bench: dict, holdout: dict, dsr: float | None = None) -> list[str]:
        failures: list[str] = []
        if not _num(oos.get("psr")) >= self.min_oos_psr:
            failures.append(f"PSR fuera de muestra < {self.min_oos_psr:.2f}")
        if not _num(dsr) >= self.min_oos_dsr:
            failures.append(f"Sharpe deflactado por pruebas múltiples < {self.min_oos_dsr:.2f}")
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
    bias: np.ndarray | None = None  # raw strategy output (before long-only clipping and shift)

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
class Registry:
    """Every registered candidate (and the benchmark) backtested on one frame.

    Building it is the expensive part of a walk-forward (ML families refit hundreds of models) and
    it does not depend on the selection universe, so :func:`run_study` builds it once per symbol
    and reuses it for every universe. It is tied to the exact frame and costs it was built with."""
    data: pl.DataFrame
    costs: CostModel
    candidates: list[Candidate]
    benchmark: Candidate


def build_registry(frame: pl.DataFrame, costs: CostModel) -> Registry:
    data = frame.sort("timestamp")
    open_ = data.get_column("open").to_numpy()
    close = data.get_column("close").to_numpy()

    def build(spec: StrategySpec, params: dict[str, Any]) -> Candidate:
        bias = spec.bias(data, params)
        held = positions_from_bias(bias)
        return Candidate(spec, params, held, bar_returns(open_, close, held, costs), bias)

    return Registry(data, costs, [build(spec, params) for spec, params in all_candidates(None, data)],
                    build(BENCHMARK, {}))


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
    effective_trials: float = 0.0
    deflated_sharpe_oos_raw_n: float | None = None
    universe: list[str] = field(default_factory=list)
    oos_returns: np.ndarray | None = None
    candidates: list[Candidate] = field(default_factory=list)
    oos_span: tuple[int, int] = (0, 0)  # [first test bar, holdout start)
    holdout_start: int = 0
    failures: list[str] = field(default_factory=list)
    equity: EquityCurve | None = None
    registry: Registry | None = None  # reusable by another universe on the same frame

    @property
    def validated(self) -> bool:
        return not self.failures

    def summary(self) -> dict[str, Any]:
        return {
            "validated": self.validated,
            "failures": self.failures,
            "n_trials": self.n_trials,
            "effective_trials": round(self.effective_trials, 2),
            "deflated_sharpe_oos": self.deflated_sharpe_oos,
            "deflated_sharpe_oos_raw_n": self.deflated_sharpe_oos_raw_n,
            "strategy_universe": self.universe,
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
    precomputed: Registry | None = None,
) -> WalkForwardResult:
    """``strategies`` (selection universe) defaults to :data:`DEFAULT_UNIVERSE`.

    Families that need a reference market (``ref_close``) are skipped when it is absent.
    ``precomputed``: a :func:`build_registry` of this same ``frame`` and ``costs`` to skip rebuilding it.
    """
    n = frame.height
    holdout_start = int(n * (1 - holdout_fraction))
    if holdout_start < train_bars + test_bars:
        raise ValueError(
            f"Datos insuficientes: {n} barras; se necesitan al menos "
            f"{math.ceil((train_bars + test_bars) / (1 - holdout_fraction))} para un fold y el holdout"
        )
    if precomputed is None:
        precomputed = build_registry(frame, costs)
    elif precomputed.costs != costs or not precomputed.data.equals(frame.sort("timestamp")):
        raise ValueError("El registro precalculado no corresponde a estos datos o costes")
    data = precomputed.data
    open_ = data.get_column("open").to_numpy()
    close = data.get_column("close").to_numpy()

    universe = strategies or UNIVERSES[DEFAULT_UNIVERSE]
    bench = precomputed.benchmark
    registry = precomputed.candidates
    cands = [c for c in registry if c.spec.name in universe]
    if not cands:
        raise ValueError(f"Ninguna estrategia disponible en el universo {universe}")

    folds_meta: list[dict[str, Any]] = []
    oos_h: list[np.ndarray] = []
    for split in walk_forward_splits(holdout_start, train_bars, test_bars):
        train_start = max(0, split.train_end - train_bars)  # rolling window
        best = _best(cands, train_start, split.train_end)
        oos_h.append(best.held[split.test_start:split.test_end])
        folds_meta.append({
            "train_start": str(data["timestamp"][train_start]),
            "test_start": str(data["timestamp"][split.test_start]),
            "test_end": str(data["timestamp"][split.test_end - 1]),
            "selected": best.key,
        })

    # Rebuild the OOS curve from the stitched positions, so a switch between candidates at a fold
    # boundary pays the real turnover from the previous fold's position (starting flat).
    oos_start = train_bars
    oos_held = np.concatenate(oos_h)
    oos_end = oos_start + oos_held.size
    span = slice(oos_start, oos_end)
    oos_returns = bar_returns(open_[span], close[span], oos_held, costs)
    for meta, split in zip(folds_meta, walk_forward_splits(holdout_start, train_bars, test_bars), strict=True):
        fs = slice(split.test_start - oos_start, split.test_end - oos_start)
        test_m = compute_metrics(oos_returns[fs], oos_held[fs], bars_per_year)
        meta["test_sharpe"] = test_m.to_dict()["sharpe"]
        meta["test_return"] = test_m.total_return
    oos = compute_metrics(oos_returns, oos_held, bars_per_year).to_dict()
    bench_held = bench.held[span].copy()
    oos_bench = compute_metrics(bar_returns(open_[span], close[span], bench_held, costs), bench_held,
                                bars_per_year).to_dict()

    dev_start = max(0, holdout_start - train_bars)
    chosen = _best(cands, dev_start, holdout_start)
    hs = slice(holdout_start, n)
    holdout = compute_metrics(chosen.returns[hs], chosen.held[hs], bars_per_year).to_dict()
    holdout_bench = compute_metrics(bench.returns[hs], bench.held[hs], bars_per_year).to_dict()

    # Live signal: re-select on the most recent train window (all data now known).
    live = _best(cands, max(0, n - train_bars), n)

    # Equity curve for the dashboard: stitched OOS curve, then the holdout of the chosen candidate.
    timestamps = data.get_column("timestamp").to_list()
    bench_oos_returns = bar_returns(open_[span], close[span], bench_held, costs)
    equity = EquityCurve(
        timestamps=[timestamps[oos_start - 1]] + timestamps[oos_start:oos_end] + timestamps[holdout_start:n],
        strategy_returns=np.concatenate([oos_returns, chosen.returns[hs]]),
        benchmark_returns=np.concatenate([bench_oos_returns, bench.returns[hs]]),
        holdout_index=oos_held.size + 1,
    )

    # Multiple testing. Every strategy in the registry counts as a trial, whatever universe is
    # used for selection (we looked at all of them), measured on the same OOS span as the statistic
    # being tested and never on the holdout. Effective trials = participation ratio of the trial
    # correlation matrix, floored at (families in the registry + extra selection procedures tried).
    trial_returns = np.column_stack([c.returns[span] for c in registry])
    trial_sharpes = [_sharpe(c.returns[span]) for c in registry]
    n_families = len({c.spec.name for c in registry})
    n_eff = max(float(n_families + EXTRA_SELECTION_PROCEDURES), effective_trials(trial_returns))
    dsr = deflated_sharpe(oos_returns, trial_sharpes, n_trials=n_eff)
    dsr_raw = deflated_sharpe(oos_returns, trial_sharpes)
    result = WalkForwardResult(
        folds=folds_meta, oos=oos, oos_benchmark=oos_bench, holdout=holdout,
        holdout_benchmark=holdout_bench, selected_for_holdout=chosen.key, live_candidate=live,
        n_trials=len(registry), deflated_sharpe_oos=None if math.isnan(dsr) else dsr,
        effective_trials=n_eff, deflated_sharpe_oos_raw_n=None if math.isnan(dsr_raw) else dsr_raw,
        universe=sorted({c.spec.name for c in cands}), oos_returns=oos_returns, candidates=cands,
        oos_span=(oos_start, oos_end), holdout_start=holdout_start, equity=equity, registry=precomputed,
    )
    result.failures = (criteria or PromotionCriteria()).evaluate(oos, oos_bench, holdout,
                                                                 result.deflated_sharpe_oos)
    stability = Counter(f["selected"] for f in folds_meta).most_common(1)[0]
    result.oos["most_selected"] = {"strategy": stability[0], "folds": stability[1], "of": len(folds_meta)}
    return result
