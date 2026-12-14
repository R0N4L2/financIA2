"""Risk statistics: stationary block bootstrap (fast, model-free) and Bayesian Student-t MCMC.

All functions are pure numpy, deterministic given ``seed`` and return losses as *positive*
fractions (a VaR of 0.05 means "lose 5% of the position's notional").

Conventions
-----------
- Historical VaR/CVaR at level ``a`` (e.g. 0.99) with tail probability ``p = 1 - a`` on a sample
  of size ``n``: sort ascending, ``k = ceil(p * n)``; ``VaR = -x_(k)`` and
  ``CVaR = -mean(x_(1..k))``. This guarantees ``CVaR >= VaR``.
- 10-day figures use overlapping 10-bar compounded windows of each bootstrap path (block
  resampling keeps the short-range dependence), never the sqrt-of-time rule.
- The MCMC model works on EWMA-standardized returns ``z_t = r_t / sigma_t`` where ``sigma_t`` is
  the RiskMetrics (lambda = 0.94) one-step-ahead forecast made at ``t - 1`` (no look-ahead).
  The 1-day predictive distribution is ``r = current_vol * (mu + sigma * T_nu)``: filtered
  historical simulation with a parametric Student-t innovation.

Caveats: the bootstrap assumes (block-)stationarity; the Student-t model with EWMA filtering is
a simplification (no skew, fixed lambda); VaR/CVaR are estimates, never guarantees.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from statistics import NormalDist
from typing import Any

import numpy as np

LEVELS = (0.95, 0.99)
EWMA_LAMBDA = 0.94
_NORMAL = NormalDist()
_MIN_OBS = 30


# --------------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------------
def _r(value: Any, digits: int = 6) -> float | None:
    """JSON-safe rounding: non-finite or missing -> None."""
    if value is None:
        return None
    value = float(value)
    return round(value, digits) if math.isfinite(value) else None


def _clean(returns: Any) -> np.ndarray:
    r = np.asarray(returns, dtype=np.float64).ravel()
    return r[np.isfinite(r)]


def _log_growth(r: np.ndarray) -> np.ndarray:
    # A simple return of -100% is a total loss; clip to keep log1p finite.
    return np.log1p(np.maximum(r, -0.999999))


def _pct(values: np.ndarray) -> dict[str, float | None]:
    v = np.asarray(values, dtype=np.float64)
    v = v[np.isfinite(v)]
    if v.size == 0:
        return {"p05": None, "p50": None, "p95": None}
    p05, p50, p95 = np.quantile(v, [0.05, 0.50, 0.95])
    return {"p05": _r(p05), "p50": _r(p50), "p95": _r(p95)}


def tail_var_cvar(sorted_x: np.ndarray, level: float) -> tuple[np.ndarray, np.ndarray]:
    """VaR/CVaR (positive losses) along the last axis of an ascending-sorted array."""
    n = sorted_x.shape[-1]
    k = max(1, math.ceil((1.0 - level) * n - 1e-9))
    var = -sorted_x[..., k - 1]
    cvar = -sorted_x[..., :k].mean(axis=-1)
    return var, cvar


def historical_var_cvar(returns: Any, level: float) -> tuple[float, float]:
    x = np.sort(_clean(returns))
    if x.size == 0:
        return float("nan"), float("nan")
    var, cvar = tail_var_cvar(x, level)
    return float(var), float(cvar)


# --------------------------------------------------------------------------------------------
# Stationary bootstrap (Politis & Romano 1994) + automatic block length (Politis & White 2004,
# corrected by Patton, Politis & White 2009)
# --------------------------------------------------------------------------------------------
def stationary_bootstrap_indices(n: int, mean_block: float, n_boot: int, rng: np.random.Generator) -> np.ndarray:
    """``(n_boot, n)`` indices. Each path starts at a uniform index; at every following step a new
    block starts (uniform index) with probability ``1 / mean_block``, otherwise the previous index
    advances by one, wrapping circularly. Block lengths are therefore Geometric(1/mean_block)."""
    if n < 1 or n_boot < 1:
        raise ValueError("n and n_boot must be positive")
    if not math.isfinite(mean_block) or mean_block < 1:
        raise ValueError("mean_block must be >= 1")
    p = 1.0 / mean_block
    starts = rng.integers(0, n, size=(n_boot, n))
    new_block = rng.random((n_boot, n)) < p
    new_block[:, 0] = True
    pos = np.arange(n)
    block_start = np.maximum.accumulate(np.where(new_block, pos, 0), axis=1)
    origin = np.take_along_axis(starts, block_start, axis=1)
    return (origin + (pos - block_start)) % n


def _pw_block_length(x: np.ndarray) -> float:
    n = x.size
    eps = x - x.mean()
    gamma0 = float(eps @ eps) / n
    if n < 8 or gamma0 <= 0:
        return 1.0
    kn = max(5, math.ceil(math.sqrt(math.log10(n))))
    m_max = min(math.ceil(math.sqrt(n)) + kn, n - 1)
    b_max = math.ceil(min(3.0 * math.sqrt(n), n / 3.0))
    threshold = 2.0 * math.sqrt(math.log10(n) / n)
    acv = np.array([float(eps[k:] @ eps[: n - k]) / n for k in range(m_max + 1)])
    rho = np.abs(acv / gamma0)
    m_hat = None
    for m in range(0, m_max - kn + 1):
        if np.all(rho[m + 1: m + kn + 1] < threshold):
            m_hat = m
            break
    big_m = m_max if m_hat is None else min(2 * max(m_hat, 1), m_max)
    k = np.arange(1, big_m + 1)
    lam = np.where(k / big_m <= 0.5, 1.0, 2.0 * (1.0 - k / big_m))  # flat-top lag window
    g_hat = float(np.sum(2.0 * lam * k * acv[1: big_m + 1]))
    lr_var = gamma0 + float(np.sum(2.0 * lam * acv[1: big_m + 1]))  # 2*pi*spectral density at 0
    if lr_var <= 0 or g_hat == 0:
        return 1.0
    d_sb = 2.0 * lr_var ** 2  # PPW (2009) correction for the stationary bootstrap
    b = (2.0 * g_hat ** 2 / d_sb) ** (1.0 / 3.0) * n ** (1.0 / 3.0)
    return float(min(max(b, 1.0), b_max))


def optimal_mean_block(returns: Any) -> dict[str, float]:
    """Mean block length = max(PW length of returns, PW length of |returns|).

    Returns are often nearly uncorrelated (PW alone would give ~1, i.e. an i.i.d. bootstrap),
    but VaR, CVaR and drawdowns depend on volatility clustering, visible in |r|. Taking the
    maximum preserves that dependence and yields wider, more conservative intervals."""
    r = _clean(returns)
    b_ret = _pw_block_length(r)
    b_abs = _pw_block_length(np.abs(r))
    return {"returns": b_ret, "abs_returns": b_abs, "mean_block": max(b_ret, b_abs)}


# --------------------------------------------------------------------------------------------
# Bootstrap metrics
# --------------------------------------------------------------------------------------------
def _path_stats(paths: np.ndarray, bars_per_year: int, horizon: int) -> dict[str, np.ndarray]:
    n = paths.shape[1]
    mean = paths.mean(axis=1)
    std = paths.std(axis=1, ddof=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        sharpe = np.where(std > 0, mean / std * math.sqrt(bars_per_year), np.nan)
    logg = _log_growth(paths)
    cum = np.cumsum(logg, axis=1)
    cagr = np.expm1(cum[:, -1] * bars_per_year / n)
    peak = np.maximum.accumulate(np.maximum(cum, 0.0), axis=1)  # equity starts at 1
    max_dd = -np.expm1(np.min(cum - peak, axis=1))
    out = {"sharpe": sharpe, "cagr": cagr, "max_drawdown": max_dd}
    one_day = np.sort(paths, axis=1)
    padded = np.concatenate([np.zeros((paths.shape[0], 1)), cum], axis=1)
    multi = np.sort(np.expm1(padded[:, horizon:] - padded[:, :-horizon]), axis=1)
    for level in LEVELS:
        tag = int(round(level * 100))
        out[f"var_{tag}_1d"], out[f"cvar_{tag}_1d"] = tail_var_cvar(one_day, level)
        out[f"var_{tag}_{horizon}d"], out[f"cvar_{tag}_{horizon}d"] = tail_var_cvar(multi, level)
    return out


def bootstrap_metrics(returns: Any, bars_per_year: int, n_boot: int = 2000, seed: int = 20240607,
                      mean_block: float | None = None, horizon: int = 10, chunk: int = 250) -> dict[str, Any]:
    """Stationary-bootstrap percentile intervals (5/50/95) for annualized Sharpe, CAGR, max
    drawdown, P(Sharpe > 0) and historical VaR/CVaR (95/99, 1-day and ``horizon``-day)."""
    r = _clean(returns)
    n = r.size
    if n < max(_MIN_OBS, 2 * horizon):
        return {"available": False, "reason": f"insufficient observations ({n})", "n_obs": int(n)}
    blocks = optimal_mean_block(r) if mean_block is None else {"mean_block": float(mean_block)}
    rng = np.random.default_rng(seed)
    point = _path_stats(r[None, :], bars_per_year, horizon)
    acc: dict[str, list[np.ndarray]] = {k: [] for k in point}
    for start in range(0, n_boot, chunk):
        size = min(chunk, n_boot - start)
        idx = stationary_bootstrap_indices(n, blocks["mean_block"], size, rng)
        for key, values in _path_stats(r[idx], bars_per_year, horizon).items():
            acc[key].append(values)
    dist = {k: np.concatenate(v) for k, v in acc.items()}
    sharpe = dist["sharpe"]
    finite_sharpe = sharpe[np.isfinite(sharpe)]
    metrics = {k: {"point": _r(point[k][0])} | _pct(dist[k]) for k in ("sharpe", "cagr", "max_drawdown")}
    # Share of bootstrap resamples with Sharpe > 0 (a resampling frequency, not a posterior P).
    metrics["prob_sharpe_positive"] = _r(float(np.mean(finite_sharpe > 0)) if finite_sharpe.size else None, 4)
    tail = {k: {"point": _r(point[k][0])} | _pct(dist[k]) for k in point if k.startswith(("var_", "cvar_"))}
    return {
        "available": True, "n_obs": int(n), "n_boot": int(n_boot), "seed": int(seed),
        "horizon_bars": int(horizon), "mean_block": _r(blocks["mean_block"], 3),
        "block_length_detail": {k: _r(v, 3) for k, v in blocks.items()},
        "metrics": metrics, "tail_risk": tail,
        "method": "stationary bootstrap (Politis-Romano 1994), block length Politis-White 2004/PPW 2009",
    }


# --------------------------------------------------------------------------------------------
# EWMA volatility (RiskMetrics)
# --------------------------------------------------------------------------------------------
def ewma_volatility(returns: Any, lam: float = EWMA_LAMBDA, seed_bars: int = _MIN_OBS) -> tuple[np.ndarray, float]:
    """``(sigma, next_sigma)``: ``sigma[t]`` is the forecast for bar t made with data up to t-1;
    ``next_sigma`` is the forecast for the next (unseen) bar. Seeded with the variance of the first
    ``seed_bars`` returns (those bars should be discarded by callers that standardize)."""
    r = _clean(returns)
    if r.size < 2:
        raise ValueError("at least two returns are required")
    seed_n = min(seed_bars, r.size)
    floor = max(1e-12, 1e-3 * float(np.std(r)))
    var = max(float(np.mean(r[:seed_n] ** 2)), floor ** 2)
    sigma = np.empty(r.size)
    for t, x in enumerate(r):
        sigma[t] = math.sqrt(var)
        var = max(lam * var + (1.0 - lam) * x * x, floor ** 2)
    return sigma, math.sqrt(var)


def standardize_returns(returns: Any, lam: float = EWMA_LAMBDA) -> tuple[np.ndarray, float]:
    r = _clean(returns)
    sigma, next_sigma = ewma_volatility(r, lam)
    return (r / sigma)[_MIN_OBS:], next_sigma


# --------------------------------------------------------------------------------------------
# Student-t distribution helpers (no scipy)
# --------------------------------------------------------------------------------------------
def _betacf(a: float, b: float, x: float) -> float:
    tiny, qab, qap, qam = 1e-300, a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 500):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-15:
            break
    return h


def _betai(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta I_x(a, b) (Numerical Recipes, Lentz continued fraction)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def student_t_pdf(x: float, nu: float) -> float:
    return math.exp(math.lgamma((nu + 1) / 2) - math.lgamma(nu / 2) - 0.5 * math.log(nu * math.pi)
                    - (nu + 1) / 2 * math.log1p(x * x / nu))


def student_t_cdf(x: float, nu: float) -> float:
    tail = 0.5 * _betai(nu / 2.0, 0.5, nu / (nu + x * x))
    return tail if x < 0 else 1.0 - tail


def student_t_ppf(p: float, nu: float) -> float:
    """Quantile of the standard Student-t (safeguarded Newton on the exact CDF)."""
    if not 0.0 < p < 1.0 or nu <= 0:
        raise ValueError("p must be in (0, 1) and nu > 0")
    if p > 0.5:
        return -student_t_ppf(1.0 - p, nu)
    if p == 0.5:
        return 0.0
    lo, hi = -1.0, 0.0
    while student_t_cdf(lo, nu) > p:
        hi, lo = lo, lo * 2.0
    x = max(lo, min(hi, _NORMAL.inv_cdf(p)))
    for _ in range(200):
        f = student_t_cdf(x, nu) - p
        if f > 0:
            hi = x
        else:
            lo = x
        step = f / max(student_t_pdf(x, nu), 1e-300)
        nxt = x - step
        if not lo < nxt < hi:
            nxt = 0.5 * (lo + hi)
        if abs(nxt - x) < 1e-13 * max(1.0, abs(x)):
            return nxt
        x = nxt
    return x


def student_t_es(level: float, nu: float) -> float:
    """Expected shortfall (positive loss) of the standard Student-t at confidence ``level``."""
    q = student_t_ppf(level, nu)
    return (nu + q * q) / (nu - 1.0) * student_t_pdf(q, nu) / (1.0 - level)


_NU_GRID = np.exp(np.linspace(math.log(2.001), math.log(1000.0), 400))


@lru_cache(maxsize=8)
def _tail_tables(level: float) -> tuple[np.ndarray, np.ndarray]:
    q = np.array([student_t_ppf(level, nu) for nu in _NU_GRID])
    es = np.array([student_t_es(level, nu) for nu in _NU_GRID])
    return q, es


def _t_tail_vectorized(level: float, nu: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(quantile, ES) of the standard t for many nu by interpolation in log(nu) on a fine exact grid."""
    q, es = _tail_tables(level)
    x = np.log(np.clip(nu, _NU_GRID[0], _NU_GRID[-1]))
    grid = np.log(_NU_GRID)
    return np.interp(x, grid, q), np.interp(x, grid, es)


# --------------------------------------------------------------------------------------------
# Bayesian Student-t via adaptive random-walk Metropolis
# --------------------------------------------------------------------------------------------
PARAMS = ("mu", "log_sigma", "log_nu_minus_2")
# Weakly-informative priors on the standardized scale:
#   mu ~ Normal(0, 1);  log sigma ~ Normal(0, 1);  nu - 2 ~ Gamma(shape=2, rate=0.1)
#   (Juárez & Steel 2010 prior shifted so that the variance exists; prior mean nu = 22).
PRIORS = {"mu": "Normal(0, 1)", "log_sigma": "Normal(0, 1)", "nu_minus_2": "Gamma(shape=2, rate=0.1)"}


def _log_post(theta: np.ndarray, z: np.ndarray) -> np.ndarray:
    """Unnormalized log posterior for rows of ``theta`` (C, 3)."""
    mu, log_s, u = theta[:, 0], theta[:, 1], theta[:, 2]
    bad = (u > 12) | (np.abs(log_s) > 20)  # outside the numerically safe region: reject
    u_c = np.minimum(u, 12.0)
    nu = 2.0 + np.exp(u_c)
    sigma = np.exp(np.clip(log_s, -20, 20))
    n = z.size
    resid = (z[None, :] - mu[:, None]) / sigma[:, None]
    quad = np.log1p(resid * resid / nu[:, None]).sum(axis=1)
    lg = np.array([math.lgamma((v + 1) / 2) - math.lgamma(v / 2) for v in nu])
    loglik = n * (lg - 0.5 * np.log(nu * math.pi) - log_s) - 0.5 * (nu + 1) * quad
    log_prior = -0.5 * mu ** 2 - 0.5 * log_s ** 2 + (2.0 * u_c - 0.1 * np.exp(u_c))
    return np.where(bad, -np.inf, loglik + log_prior)


def _autocov(x: np.ndarray) -> np.ndarray:
    n = x.size
    xc = x - x.mean()
    size = 1 << (2 * n - 1).bit_length()
    f = np.fft.rfft(xc, size)
    return np.fft.irfft(f * np.conj(f), size)[:n] / n


def split_rhat_ess(draws: np.ndarray) -> tuple[float, float]:
    """Split R-hat and ESS (Gelman et al. BDA3 / Stan: Geyer initial monotone sequence) for
    ``draws`` of shape (chains, samples)."""
    c, s = draws.shape
    half = s // 2
    chains = np.concatenate([draws[:, :half], draws[:, half: 2 * half]], axis=0)
    m, n = chains.shape
    means = chains.mean(axis=1)
    variances = chains.var(axis=1, ddof=1)
    w = variances.mean()
    b = n * means.var(ddof=1)
    var_plus = (n - 1) / n * w + b / n
    if w <= 0:
        return float("nan"), float("nan")
    rhat = math.sqrt(var_plus / w)
    acov = np.mean([_autocov(ch) for ch in chains], axis=0)
    rho = 1.0 - (w - acov) / var_plus
    rho[0] = 1.0
    tau, prev = -1.0, math.inf
    for t in range(0, n - 1, 2):
        pair = rho[t] + rho[t + 1]
        if pair <= 0:
            break
        pair = min(pair, prev)  # initial monotone sequence
        tau += 2.0 * pair
        prev = pair
    ess = m * n / max(tau, 1.0 / math.log10(max(m * n, 10)))
    return float(rhat), float(min(ess, m * n * math.log10(m * n)))


@dataclass
class MCMCResult:
    draws: dict[str, np.ndarray]          # each (chains, samples), on the sampling scale
    acceptance_rate: list[float]
    rhat: dict[str, float]
    ess: dict[str, float]
    n_obs: int
    seed: int

    @property
    def mu(self) -> np.ndarray:
        return self.draws["mu"].ravel()

    @property
    def sigma(self) -> np.ndarray:
        return np.exp(self.draws["log_sigma"].ravel())

    @property
    def nu(self) -> np.ndarray:
        return 2.0 + np.exp(self.draws["log_nu_minus_2"].ravel())

    @property
    def converged(self) -> bool:
        return all(math.isfinite(v) and v < 1.05 for v in self.rhat.values()) and min(self.ess.values()) >= 100

    def summary(self) -> dict[str, Any]:
        post = {}
        for name, values in (("mu", self.mu), ("sigma", self.sigma), ("nu", self.nu)):
            post[name] = {"mean": _r(np.mean(values))} | _pct(values)
        return {
            "model": "z_t ~ StudentT(nu, mu, sigma), z_t = r_t / EWMA_sigma_t (lambda=0.94)",
            "priors": PRIORS, "posterior": post, "n_obs": self.n_obs, "seed": self.seed,
            "diagnostics": {
                "acceptance_rate": [_r(a, 3) for a in self.acceptance_rate],
                "rhat": {k: _r(v, 4) for k, v in self.rhat.items()},
                "ess": {k: _r(v, 1) for k, v in self.ess.items()},
                "converged": self.converged,
            },
        }


def mcmc_student_t(z: Any, n_samples: int = 1000, n_chains: int = 4, seed: int = 20240607,
                   n_warmup: int | None = None) -> MCMCResult:
    """Posterior of (mu, log sigma, log(nu-2)) for a Student-t sample ``z`` (normally the
    EWMA-standardized returns, see :func:`standardize_returns`).

    Sampler: random-walk Metropolis, ``n_chains`` chains run in lock-step from over-dispersed
    starts. During warm-up the Gaussian proposal covariance is adapted (Haario et al. 2001,
    pooled chains) and its scale is tuned by Robbins-Monro towards 23.4% acceptance; adaptation
    is frozen afterwards so the retained draws come from a valid (time-homogeneous) chain."""
    z = _clean(z)
    n = z.size
    if n < _MIN_OBS:
        raise ValueError(f"insufficient observations for MCMC ({n})")
    if n_chains < 2:
        raise ValueError("at least two chains are required for R-hat")
    warmup = int(n_warmup if n_warmup is not None else max(1000, n_samples))
    rng = np.random.default_rng(seed)
    d = len(PARAMS)
    med = float(np.median(z))
    mad = float(np.median(np.abs(z - med))) * 1.4826 or float(np.std(z)) or 1.0
    center = np.array([med, math.log(mad), math.log(4.0)])
    theta = center + rng.normal(0.0, 1.0, (n_chains, d)) * np.array([0.1, 0.3, 1.0])
    logp = _log_post(theta, z)
    cov = np.diag([1.0 / n, 0.5 / n, 10.0 / n])
    log_scale = math.log(2.38 / math.sqrt(d))
    chol = np.linalg.cholesky(cov)
    history = np.empty((warmup, n_chains, d))
    kept = np.empty((n_samples, n_chains, d))
    accepted = np.zeros(n_chains)
    window_acc = 0.0
    for it in range(warmup + n_samples):
        prop = theta + math.exp(log_scale) * rng.standard_normal((n_chains, d)) @ chol.T
        logp_prop = _log_post(prop, z)
        accept = np.log(rng.random(n_chains)) < (logp_prop - logp)
        theta = np.where(accept[:, None], prop, theta)
        logp = np.where(accept, logp_prop, logp)
        if it < warmup:
            history[it] = theta
            window_acc += accept.mean()
            if (it + 1) % 50 == 0:
                log_scale += (window_acc / 50 - 0.234) * 2.0 / math.sqrt((it + 1) / 50)
                window_acc = 0.0
                if it + 1 >= 200:
                    recent = history[(it + 1) // 2: it + 1].reshape(-1, d)
                    cov = np.cov(recent, rowvar=False) + 1e-10 * np.eye(d)
                    chol = np.linalg.cholesky(cov)
        else:
            kept[it - warmup] = theta
            accepted += accept
    draws = {name: kept[:, :, i].T.copy() for i, name in enumerate(PARAMS)}
    rhat, ess = {}, {}
    for name, values in draws.items():
        rhat[name], ess[name] = split_rhat_ess(values)
    return MCMCResult(draws, (accepted / n_samples).tolist(), rhat, ess, n, int(seed))


def posterior_predictive_risk(result: MCMCResult, current_vol: float, seed: int = 20240607,
                              sims_per_draw: int = 50) -> dict[str, Any]:
    """1-day VaR/CVaR (95/99) of ``r = current_vol * (mu + sigma * T_nu)``.

    - ``p05/p50/p95``: posterior distribution of the per-draw (analytic) VaR/CVaR, i.e. a 90%
      credible interval for the risk measure (parameter uncertainty).
    - ``predictive``: the measure of the posterior predictive mixture, estimated by simulation
      (integrates parameter uncertainty into the loss distribution itself)."""
    if not math.isfinite(current_vol) or current_vol <= 0:
        raise ValueError("current_vol must be positive and finite")
    mu, sigma, nu = result.mu, result.sigma, result.nu
    rng = np.random.default_rng(seed)
    t = rng.standard_t(np.repeat(nu, sims_per_draw))
    sims = np.sort(current_vol * (np.repeat(mu, sims_per_draw) + np.repeat(sigma, sims_per_draw) * t))
    out: dict[str, Any] = {"current_vol": _r(current_vol, 8), "horizon_bars": 1, "credible_interval": 0.90}
    for level in LEVELS:
        tag = int(round(level * 100))
        q, es = _t_tail_vectorized(level, nu)
        var = current_vol * (sigma * q - mu)
        cvar = current_vol * (sigma * es - mu)
        pv, pc = tail_var_cvar(sims, level)
        out[f"var_{tag}_1d"] = {"predictive": _r(pv), "mean": _r(np.mean(var))} | _pct(var)
        out[f"cvar_{tag}_1d"] = {"predictive": _r(pc), "mean": _r(np.mean(cvar))} | _pct(cvar)
    return out


# --------------------------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------------------------
def risk_profile(returns: Any, current_vol: float | None = None, bars_per_year: int = 252,
                 method: str = "both", seed: int = 20240607, n_boot: int = 2000,
                 n_samples: int = 2000) -> dict[str, Any]:
    """JSON-serializable risk profile. ``current_vol``: 1-day volatility forecast to scale the
    MCMC predictive (default: RiskMetrics EWMA forecast of ``returns`` for the next bar).

    ``cvar_99_1d_for_sizing`` is the MORE conservative of the bootstrap point estimate
    (historical, unconditional) and, when the MCMC converged, the posterior 95th percentile of
    the vol-conditional CVaR: in calm markets the conditional figure alone would loosen the cap
    just before volatility clusters return. Horizon is one bar of ``returns``."""
    if method not in {"bootstrap", "mcmc", "both"}:
        raise ValueError("method must be 'bootstrap', 'mcmc' or 'both'")
    r = _clean(returns)
    profile: dict[str, Any] = {"method": method, "n_obs": int(r.size), "bars_per_year": int(bars_per_year),
                               "seed": int(seed), "cvar_99_1d_for_sizing": None, "cvar_source": None,
                               "warnings": []}
    if r.size < 2 * _MIN_OBS:
        profile["warnings"].append(f"Muestra insuficiente para estimar riesgo ({r.size} observaciones)")
        return profile
    if float(np.std(r)) == 0.0:
        profile["warnings"].append("Serie sin variación: riesgo no estimable")
        return profile
    if method in {"bootstrap", "both"}:
        boot = bootstrap_metrics(r, bars_per_year, n_boot=n_boot, seed=seed)
        profile["bootstrap"] = boot
        if boot.get("available"):
            profile["cvar_99_1d_for_sizing"] = boot["tail_risk"]["cvar_99_1d"]["point"]
            profile["cvar_source"] = "bootstrap_point"
    if method in {"mcmc", "both"}:
        z, ewma_next = standardize_returns(r)
        vol = float(current_vol) if current_vol is not None else ewma_next
        if not math.isfinite(vol) or vol <= 0:
            profile["warnings"].append("Volatilidad actual inválida: MCMC omitido")
        else:
            fit = mcmc_student_t(z, n_samples=n_samples, seed=seed)
            mcmc = fit.summary() | {"predictive_risk": posterior_predictive_risk(fit, vol, seed=seed)}
            profile["mcmc"] = mcmc
            profile["current_vol"] = _r(vol, 8)
            mcmc_p95 = mcmc["predictive_risk"]["cvar_99_1d"]["p95"]
            if fit.converged and mcmc_p95 is not None:
                boot_point = profile["cvar_99_1d_for_sizing"]
                if boot_point is None or mcmc_p95 > boot_point:
                    profile["cvar_99_1d_for_sizing"] = mcmc_p95
                    profile["cvar_source"] = "mcmc_posterior_p95"
                else:
                    profile["cvar_source"] = "bootstrap_point (>= mcmc_posterior_p95)"
            else:
                profile["warnings"].append("MCMC no convergió (R-hat >= 1.05 o ESS < 100): se usa bootstrap")
    profile["caveats"] = [
        "El bootstrap supone estacionariedad por bloques; cambios de régimen no observados no están cubiertos.",
        "El modelo Student-t con filtro EWMA es una simplificación (sin asimetría, lambda fijo).",
        "VaR/CVaR son estimaciones estadísticas, no garantías de pérdida máxima.",
    ]
    return profile
