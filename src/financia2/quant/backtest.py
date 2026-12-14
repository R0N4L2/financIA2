"""Vectorized spot backtest with next-open execution, fees, slippage and honest metrics.

Timing convention (no look-ahead):
- ``bias[t]`` is decided with the close of bar t.
- The position for bar t+1 is executed at the *open* of bar t+1, paying costs on turnover.
- Bar t return = overnight gap with the previous position, then open->close with the new one.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from statistics import NormalDist

import numpy as np

_NORMAL = NormalDist()


@dataclass(frozen=True)
class CostModel:
    fees_bps: float = 10.0
    slippage_bps: float = 5.0

    def __post_init__(self) -> None:
        if self.fees_bps < 0 or self.slippage_bps < 0:
            raise ValueError("Costs must be non-negative")

    @property
    def per_unit_turnover(self) -> float:
        return (self.fees_bps + self.slippage_bps) / 10_000.0


def positions_from_bias(bias: np.ndarray) -> np.ndarray:
    """Spot long/flat exposure held during each bar (decided at previous close).

    ``bias`` may be discrete (-1/0/1) or a target exposure. Long-only and unlevered by risk
    policy: values are clipped to [0, 1], so -1 (bearish) means flat, never short.
    """
    desired = np.clip(np.nan_to_num(np.asarray(bias, dtype=np.float64)), 0.0, 1.0)
    held = np.empty_like(desired)
    held[0] = 0.0
    held[1:] = desired[:-1]
    return held


def bar_returns(open_: np.ndarray, close: np.ndarray, held: np.ndarray, costs: CostModel) -> np.ndarray:
    open_ = np.asarray(open_, dtype=np.float64)
    close = np.asarray(close, dtype=np.float64)
    prev_close = np.concatenate(([open_[0]], close[:-1]))
    prev_held = np.concatenate(([0.0], held[:-1]))
    gap = open_ / prev_close - 1.0
    intrabar = close / open_ - 1.0
    turnover = np.abs(held - prev_held)
    growth = (1 + prev_held * gap) * (1 - turnover * costs.per_unit_turnover) * (1 + held * intrabar)
    return growth - 1.0


def trade_returns(returns: np.ndarray, held: np.ndarray) -> list[float]:
    """Compounded return of each long episode (net of costs)."""
    trades: list[float] = []
    growth = None
    for r, h in zip(returns, held, strict=True):
        exiting_now = growth is not None and h == 0
        if h > 0 or exiting_now:
            growth = (growth if growth is not None else 1.0) * (1 + r)
        if exiting_now:
            trades.append(growth - 1.0)
            growth = None
    if growth is not None:
        trades.append(growth - 1.0)
    return trades


def probabilistic_sharpe(returns: np.ndarray, benchmark_sr: float = 0.0) -> float:
    """PSR (Bailey & López de Prado): P(true per-bar Sharpe > benchmark_sr)."""
    r = np.asarray(returns, dtype=np.float64)
    n = r.size
    std = r.std(ddof=1) if n > 1 else 0.0
    if n < 3 or std == 0:
        return float("nan")
    sr = r.mean() / std
    z = (r - r.mean()) / std
    skew = float(np.mean(z**3))
    kurt = float(np.mean(z**4))
    denom = 1 - skew * sr + (kurt - 1) / 4 * sr**2
    if denom <= 0:
        return float("nan")
    return float(_NORMAL.cdf((sr - benchmark_sr) * math.sqrt(n - 1) / math.sqrt(denom)))


def effective_trials(trial_returns: np.ndarray) -> float:
    """Effective number of independent trials (participation ratio of the correlation spectrum).

    ``trial_returns`` has one column per trial. N_eff = (sum eigenvalues)^2 / sum eigenvalues^2,
    which equals N for uncorrelated trials and 1 for identical ones. Constant columns are dropped.
    """
    x = np.asarray(trial_returns, dtype=np.float64)
    if x.ndim != 2 or x.shape[1] == 0:
        return 0.0
    x = x[:, x.std(axis=0) > 0]
    if x.shape[1] < 2:
        return float(x.shape[1])
    eig = np.clip(np.linalg.eigvalsh(np.corrcoef(x, rowvar=False)), 0.0, None)
    return float(eig.sum() ** 2 / np.sum(eig**2))


def expected_max_sharpe(trial_sharpes: list[float], n_trials: float | None = None) -> float:
    """Sharpe expected from the best of ``n_trials`` independent trials under the null (per bar)."""
    trials = [s for s in trial_sharpes if math.isfinite(s)]
    n = float(n_trials if n_trials is not None else len(trials))
    if len(trials) < 2 or n <= 1:
        return 0.0
    gamma = 0.5772156649
    return math.sqrt(float(np.var(trials, ddof=1))) * (
        (1 - gamma) * _NORMAL.inv_cdf(1 - 1 / n) + gamma * _NORMAL.inv_cdf(1 - 1 / (n * math.e))
    )


def deflated_sharpe(returns: np.ndarray, trial_sharpes: list[float], n_trials: float | None = None) -> float:
    """DSR: PSR against the Sharpe expected from the best of N independent trials.

    ``n_trials`` defaults to the number of finite trial Sharpes; pass an effective number when
    the trials are correlated (see :func:`effective_trials`).
    """
    trials = [s for s in trial_sharpes if math.isfinite(s)]
    n_trials_raw = len(trials)
    if n_trials_raw < 2 or (n_trials is not None and n_trials <= 1):
        return probabilistic_sharpe(returns)
    return probabilistic_sharpe(returns, expected_max_sharpe(trials, n_trials))


@dataclass(frozen=True)
class Metrics:
    bars: int
    total_return: float
    cagr: float
    annual_volatility: float
    sharpe: float
    sortino: float
    max_drawdown: float
    calmar: float
    exposure: float
    trades: int
    win_rate: float
    avg_trade_return: float
    psr: float

    def to_dict(self) -> dict[str, float | int]:
        return {k: (None if isinstance(v, float) and not math.isfinite(v) else v)
                for k, v in asdict(self).items()}


def compute_metrics(returns: np.ndarray, held: np.ndarray, bars_per_year: int) -> Metrics:
    r = np.asarray(returns, dtype=np.float64)
    h = np.asarray(held, dtype=np.float64)
    n = r.size
    if n == 0:
        raise ValueError("No returns to evaluate")
    equity = np.cumprod(1 + r)
    total = float(equity[-1] - 1)
    years = n / bars_per_year
    cagr = float(equity[-1] ** (1 / years) - 1) if equity[-1] > 0 else -1.0
    std = float(r.std(ddof=1)) if n > 1 else 0.0
    ann_vol = std * math.sqrt(bars_per_year)
    sharpe = float(r.mean() / std * math.sqrt(bars_per_year)) if std > 0 else float("nan")
    downside = r[r < 0]
    dstd = float(np.sqrt(np.mean(downside**2))) if downside.size else 0.0
    sortino = float(r.mean() / dstd * math.sqrt(bars_per_year)) if dstd > 0 else float("nan")
    peak = np.maximum.accumulate(np.concatenate(([1.0], equity)))[1:]
    max_dd = float(np.min(equity / peak - 1))
    calmar = cagr / abs(max_dd) if max_dd < 0 else float("nan")
    trades = trade_returns(r, h)
    return Metrics(
        bars=n, total_return=total, cagr=cagr, annual_volatility=ann_vol, sharpe=sharpe,
        sortino=sortino, max_drawdown=max_dd, calmar=calmar, exposure=float(h.mean()),
        trades=len(trades),
        win_rate=float(np.mean([t > 0 for t in trades])) if trades else float("nan"),
        avg_trade_return=float(np.mean(trades)) if trades else float("nan"),
        psr=probabilistic_sharpe(r),
    )
