"""ML / statistical strategy families with internal rolling re-fit (strictly causal).

Shared protocol for the supervised models (``ml_logistic``, ``ml_gbm``):
- Refit points are a fixed calendar of bar indices ``T = k * refit_every`` (independent of data).
- At the close of T the model is fit on a trailing window of at most ``window`` rows i with
  ``i + horizon + embargo <= T`` (labels fully realised, purged and embargoed) and finite features.
- Features are standardized with the mean/std of that training window only, then clipped to +-5.
- The fitted model predicts ``p = P(close[t + h] > close[t])`` for rows ``t in [T, T + refit_every)``.
- Exposure = ``clip((p - 0.5) / PREDICTIVE_EDGE_SCALE, 0, 1)`` quantized to 0.25 steps: 0.5 or less
  is flat, p >= 0.6 is fully invested. Warm-up, failed fits and invalid rows -> 0 (flat).

``hmm_regime`` (unsupervised, no labels -> no purge needed) and ``bayes_trend`` (closed form) use
their own documented, equally causal procedures. Paper/research use only: an ML signal that looks
good in-sample proves nothing; it must pass the walk-forward, DSR and the untouched holdout.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from functools import partial

import numpy as np
import polars as pl

from financia2.quant.accel import NUMBA_AVAILABLE, njit
from financia2.quant.indicators import log_return, realized_vol
from financia2.quant.ml.features import causal_features, forward_up_label, training_indices

REFIT_EVERY = 63          # ~quarterly on daily bars
TRAIN_WINDOW = 1000       # trailing rows used at each fit (~4 years of daily bars)
MIN_TRAIN = 252           # minimum usable rows before the first fit
EMBARGO = 5               # extra bars between the last label used and the fit time
PREDICTIVE_EDGE_SCALE = 0.1   # p = 0.6 -> full exposure for predictive classifiers
POSTERIOR_EDGE_SCALE = 0.5    # P(drift > 0) = 1 -> full exposure (i.e. exposure = 2p - 1)
LOGIT_L2 = 10.0           # ridge penalty (standardized features, sum-of-loss scale)
Z_CLIP = 5.0

EXPOSURE_STEP = 0.25      # same step as strategies.EXPOSURE_STEP (not imported: avoids an import cycle
                          # once strategies.py registers these families); a test keeps them equal.

FitFn = Callable[[np.ndarray, np.ndarray], Callable[[np.ndarray], np.ndarray] | None]


def _quantize(exposure: np.ndarray) -> np.ndarray:
    clean = np.clip(np.nan_to_num(np.asarray(exposure, dtype=np.float64), nan=0.0), 0.0, 1.0)
    return np.floor(clean / EXPOSURE_STEP + 1e-9) * EXPOSURE_STEP


def prob_to_exposure(p: np.ndarray, scale: float) -> np.ndarray:
    """Map a probability of "up" to a long-only exposure; NaN (no model) -> 0."""
    p = np.asarray(p, dtype=np.float64)
    raw = np.where(np.isfinite(p), (p - 0.5) / scale, 0.0)
    return _quantize(np.clip(raw, 0.0, 1.0))


def _standardizer(x_train: np.ndarray) -> Callable[[np.ndarray], np.ndarray]:
    mean = x_train.mean(axis=0)
    std = x_train.std(axis=0)
    std = np.where(std > 1e-12, std, 1.0)
    return lambda x: np.clip((x - mean) / std, -Z_CLIP, Z_CLIP)


_FIT_ERRORS = (np.linalg.LinAlgError, ValueError, FloatingPointError)


def _fit_jobs(
    frame: pl.DataFrame, horizon: int, *, refit_every: int, window: int, embargo: int, min_train: int,
) -> tuple[int, list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]]:
    """Independent refit tasks ``(seg, x_train_scaled, y_train, x_seg_scaled)`` of the fixed calendar.

    Each task only holds rows <= its own fit time, so tasks can run in any order or process."""
    x, valid = causal_features(frame)
    y = forward_up_label(frame.get_column("close").to_numpy(), horizon)
    n = frame.height
    jobs = []
    for fit_at in range(0, n, refit_every):
        idx = training_indices(fit_at, horizon, embargo, window, valid)
        if len(idx) < min_train:
            continue
        seg = np.arange(fit_at, min(n, fit_at + refit_every))
        seg = seg[valid[seg]]
        if len(seg) == 0:
            continue
        scale = _standardizer(x[idx])
        try:
            jobs.append((seg, scale(x[idx]), y[idx], scale(x[seg])))
        except _FIT_ERRORS:
            continue
    return n, jobs


def _run_job(fit: FitFn, job: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]) -> np.ndarray | None:
    """Fit on one training window and predict its segment; ``None`` = no model (row stays flat)."""
    _, x_train, y_train, x_seg = job
    try:
        predict = fit(x_train, y_train)
        if predict is None:
            return None
        return np.asarray(predict(x_seg), dtype=np.float64)
    except _FIT_ERRORS:
        return None


def rolling_fit_predict(
    frame: pl.DataFrame, horizon: int, fit: FitFn, *, refit_every: int = REFIT_EVERY,
    window: int = TRAIN_WINDOW, embargo: int = EMBARGO, min_train: int = MIN_TRAIN,
    parallel: bool = False,
) -> np.ndarray:
    """Walk through the series refitting at fixed points; return P(up) per row (NaN = no model).

    ``parallel=True`` runs the refits in the shared process pool (:mod:`financia2.quant.parallel`);
    ``fit`` must then be a module-level function. Results are identical either way."""
    n, jobs = _fit_jobs(frame, horizon, refit_every=refit_every, window=window, embargo=embargo,
                        min_train=min_train)
    if parallel:
        from financia2.quant.parallel import ordered_map

        preds = ordered_map(partial(_run_job, fit), jobs)
    else:
        preds = [_run_job(fit, job) for job in jobs]
    prob = np.full(n, np.nan)
    for (seg, *_), p in zip(jobs, preds, strict=True):
        if p is not None:
            prob[seg] = np.where(np.isfinite(p), np.clip(p, 0.0, 1.0), np.nan)
    return prob


# ---------------------------------------------------------------- logistic regression (numpy IRLS)

def fit_logistic(x: np.ndarray, y: np.ndarray, l2: float = LOGIT_L2, max_iter: int = 25,
                 tol: float = 1e-8) -> np.ndarray | None:
    """L2-regularized logistic regression by Newton/IRLS; intercept not penalized. Returns weights."""
    design = np.column_stack([np.ones(len(x)), x])
    penalty = np.full(design.shape[1], l2)
    penalty[0] = 0.0
    w = np.zeros(design.shape[1])
    base = float(np.clip(y.mean(), 1e-3, 1 - 1e-3))
    w[0] = math.log(base / (1 - base))
    for _ in range(max_iter):
        p = 1.0 / (1.0 + np.exp(-np.clip(design @ w, -30, 30)))
        grad = design.T @ (p - y) + penalty * w
        hess = (design * (p * (1 - p))[:, None]).T @ design + np.diag(penalty + 1e-9)
        step = np.linalg.solve(hess, grad)
        w -= step
        if not np.all(np.isfinite(w)):
            return None
        if float(np.max(np.abs(step))) < tol:
            break
    return w


def _logistic_fit(x: np.ndarray, y: np.ndarray):
    w = fit_logistic(x, y)
    if w is None:
        return None
    return lambda z: 1.0 / (1.0 + np.exp(-np.clip(w[0] + z @ w[1:], -30, 30)))


def ml_logistic(frame: pl.DataFrame, horizon: int) -> np.ndarray:
    """Ridge logistic regression on causal features predicting P(forward ``horizon`` return > 0)."""
    return prob_to_exposure(rolling_fit_predict(frame, horizon, _logistic_fit), PREDICTIVE_EDGE_SCALE)


# ---------------------------------------------------------------- gradient boosting (optional sklearn)

GBM_PARAMS = dict(
    learning_rate=0.05, max_iter=60, max_depth=2, max_leaf_nodes=4, min_samples_leaf=50,
    l2_regularization=1.0, early_stopping=False, random_state=0,
)


def _gbm_fit(x: np.ndarray, y: np.ndarray):
    """Module-level (picklable) fit used by :func:`ml_gbm`, sequentially or in worker processes."""
    from sklearn.ensemble import HistGradientBoostingClassifier  # lazy: optional dependency

    if np.unique(y).size < 2:
        rate = float(y.mean())
        return lambda z: np.full(len(z), rate)
    model = HistGradientBoostingClassifier(**GBM_PARAMS).fit(x, y.astype(np.int64))
    col = int(np.flatnonzero(model.classes_ == 1)[0])
    return lambda z: model.predict_proba(z)[:, col]


def ml_gbm(frame: pl.DataFrame, horizon: int) -> np.ndarray:
    """Shallow, heavily regularized HistGradientBoosting classifier (needs the "ml" extra).

    The ~60 to 250 refits are independent and scikit-learn holds the GIL, so they run in the
    shared process pool (one OpenMP thread per worker); the result is identical to the loop."""
    from threadpoolctl import threadpool_limits  # installed with scikit-learn

    # ~1000 x 11 rows: one OpenMP thread is as fast and avoids oversubscription when the
    # walk-forward or other tasks share the CPU (CLAUDE.md: conservative resource limits).
    with threadpool_limits(limits=1, user_api="openmp"):
        prob = rolling_fit_predict(frame, horizon, _gbm_fit, parallel=True)
    return prob_to_exposure(prob, PREDICTIVE_EDGE_SCALE)


# ---------------------------------------------------------------- Gaussian HMM (numpy Baum-Welch)

HMM_WINDOW = 1000
HMM_MIN_TRAIN = 252
HMM_FIRST_ITER = 50       # EM iterations for the first fit (deterministic quantile init)
HMM_WARM_ITER = 10        # later fits start from the previous (past-only) parameters
HMM_TOL = 1e-4
HMM_COV_FLOOR = 1e-3      # ridge on covariances (standardized units) against degeneracy
HMM_STAY = 0.95


def _forward_kernel(rows: list[list[float]], trans: list[list[float]]) -> tuple[list, list]:
    """Scaled forward recursion in plain Python (K <= 3 unrolled: ~5x faster than per-row numpy)."""
    k = len(trans)
    alpha: list = []
    scale: list = []
    if k == 2:
        (a00, a01), (a10, a11) = trans
        p0 = p1 = 0.5
        for b0, b1 in rows:
            c0 = b0 * (p0 * a00 + p1 * a10)
            c1 = b1 * (p0 * a01 + p1 * a11)
            c = (c0 + c1) or 1e-300
            p0, p1 = c0 / c, c1 / c
            alpha.append((p0, p1))
            scale.append(c)
        return alpha, scale
    if k == 3:
        (a00, a01, a02), (a10, a11, a12), (a20, a21, a22) = trans
        p0 = p1 = p2 = 1.0 / 3
        for b0, b1, b2 in rows:
            c0 = b0 * (p0 * a00 + p1 * a10 + p2 * a20)
            c1 = b1 * (p0 * a01 + p1 * a11 + p2 * a21)
            c2 = b2 * (p0 * a02 + p1 * a12 + p2 * a22)
            c = (c0 + c1 + c2) or 1e-300
            p0, p1, p2 = c0 / c, c1 / c, c2 / c
            alpha.append((p0, p1, p2))
            scale.append(c)
        return alpha, scale
    cols = [list(col) for col in zip(*trans, strict=True)]
    prev = [1.0 / k] * k
    for bt in rows:
        cur = [bt[j] * sum(a * p for a, p in zip(cols[j], prev, strict=True)) for j in range(k)]
        c = sum(cur) or 1e-300
        prev = [v / c for v in cur]
        alpha.append(prev)
        scale.append(c)
    return alpha, scale


def _backward_kernel(rows: list[list[float]], scale: list[float], trans: list[list[float]]) -> list:
    """Scaled backward recursion matching ``_forward_kernel`` (Rabiner scaling)."""
    k = len(trans)
    n = len(rows)
    beta: list = [None] * n
    nxt = [1.0] * k
    beta[-1] = tuple(nxt)
    if k == 2:
        (a00, a01), (a10, a11) = trans
        n0 = n1 = 1.0
        for t in range(n - 2, -1, -1):
            b0, b1 = rows[t + 1]
            w0, w1, c = b0 * n0, b1 * n1, scale[t + 1]
            n0, n1 = (a00 * w0 + a01 * w1) / c, (a10 * w0 + a11 * w1) / c
            beta[t] = (n0, n1)
        return beta
    if k == 3:
        (a00, a01, a02), (a10, a11, a12), (a20, a21, a22) = trans
        n0 = n1 = n2 = 1.0
        for t in range(n - 2, -1, -1):
            b0, b1, b2 = rows[t + 1]
            w0, w1, w2, c = b0 * n0, b1 * n1, b2 * n2, scale[t + 1]
            n0 = (a00 * w0 + a01 * w1 + a02 * w2) / c
            n1 = (a10 * w0 + a11 * w1 + a12 * w2) / c
            n2 = (a20 * w0 + a21 * w1 + a22 * w2) / c
            beta[t] = (n0, n1, n2)
        return beta
    for t in range(n - 2, -1, -1):
        w = [rows[t + 1][j] * nxt[j] for j in range(k)]
        nxt = [sum(a * v for a, v in zip(trans[i], w, strict=True)) / scale[t + 1] for i in range(k)]
        beta[t] = tuple(nxt)
    return beta


@njit
def _forward_array(b: np.ndarray, trans: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Compiled twin of :func:`_forward_kernel` (same operations, same order: bit-identical)."""
    n, k = b.shape
    alpha = np.empty((n, k))
    scale = np.empty(n)
    prev = np.empty(k)
    cur = np.empty(k)
    for j in range(k):
        prev[j] = 1.0 / k
    for t in range(n):
        for j in range(k):
            acc = prev[0] * trans[0, j]
            for i in range(1, k):
                acc += prev[i] * trans[i, j]
            cur[j] = b[t, j] * acc
        c = cur[0]
        for j in range(1, k):
            c += cur[j]
        if c == 0.0:
            c = 1e-300
        for j in range(k):
            prev[j] = cur[j] / c
            alpha[t, j] = prev[j]
        scale[t] = c
    return alpha, scale


@njit
def _backward_array(b: np.ndarray, scale: np.ndarray, trans: np.ndarray) -> np.ndarray:
    """Compiled twin of :func:`_backward_kernel` (bit-identical)."""
    n, k = b.shape
    beta = np.empty((n, k))
    nxt = np.ones(k)
    w = np.empty(k)
    for j in range(k):
        beta[n - 1, j] = 1.0
    for t in range(n - 2, -1, -1):
        c = scale[t + 1]
        for j in range(k):
            w[j] = b[t + 1, j] * nxt[j]
        for i in range(k):
            acc = trans[i, 0] * w[0]
            for j in range(1, k):
                acc += trans[i, j] * w[j]
            beta[t, i] = acc / c
        for i in range(k):
            nxt[i] = beta[t, i]
    return beta


# The compiled twins reproduce the unrolled K = 2 and K = 3 branches exactly (plain left-to-right
# float sums). The generic K > 3 Python branch uses built-in ``sum``, which since Python 3.12 is
# compensated (Neumaier), so those sizes keep the Python kernel. The registry only uses K = 2, 3.
_COMPILED_MAX_STATES = 3


def _use_compiled(k: int) -> bool:
    return NUMBA_AVAILABLE and k <= _COMPILED_MAX_STATES


def forward_filter(b: np.ndarray, trans: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Scaled forward recursion; compiled when Numba is installed, exact Python otherwise."""
    if _use_compiled(len(trans)):
        return _forward_array(np.ascontiguousarray(b, dtype=np.float64),
                              np.ascontiguousarray(trans, dtype=np.float64))
    alpha, scale = _forward_kernel(b.tolist(), trans.tolist())
    return np.asarray(alpha), np.asarray(scale)


def backward_pass(b: np.ndarray, scale: np.ndarray, trans: np.ndarray) -> np.ndarray:
    if _use_compiled(len(trans)):
        return _backward_array(np.ascontiguousarray(b, dtype=np.float64),
                               np.ascontiguousarray(scale, dtype=np.float64),
                               np.ascontiguousarray(trans, dtype=np.float64))
    return np.asarray(_backward_kernel(b.tolist(), scale.tolist(), trans.tolist()))


class GaussianHMM:
    """Minimal full-covariance Gaussian HMM; ``filter`` is forward-only (never smoothing)."""

    def __init__(self, means: np.ndarray, covs: np.ndarray, trans: np.ndarray) -> None:
        self.means, self.covs, self.trans = means, covs, trans

    @classmethod
    def from_quantiles(cls, obs: np.ndarray, k: int) -> GaussianHMM:
        edges = np.quantile(obs[:, 0], np.linspace(0, 1, k + 1)[1:-1])
        group = np.searchsorted(edges, obs[:, 0], side="right")
        d = obs.shape[1]
        means = np.zeros((k, d))
        covs = np.zeros((k, d, d))
        for s in range(k):
            part = obs[group == s] if np.any(group == s) else obs
            means[s] = part.mean(axis=0)
            covs[s] = np.cov(part.T) + HMM_COV_FLOOR * np.eye(d) if len(part) > d else np.eye(d)
        trans = np.full((k, k), (1 - HMM_STAY) / max(k - 1, 1))
        np.fill_diagonal(trans, HMM_STAY if k > 1 else 1.0)
        return cls(means, covs, trans)

    def _emission(self, obs: np.ndarray) -> np.ndarray:
        """Row-rescaled emission likelihoods (constant per row cancels in normalized recursions)."""
        k, d = self.means.shape
        logb = np.empty((len(obs), k))
        for s in range(k):
            chol = np.linalg.cholesky(self.covs[s])
            sol = np.linalg.solve(chol, (obs - self.means[s]).T)
            logb[:, s] = -0.5 * (sol * sol).sum(axis=0) - np.log(np.diag(chol)).sum() - 0.5 * d * math.log(2 * math.pi)
        return np.exp(logb - logb.max(axis=1, keepdims=True))

    def filter(self, obs: np.ndarray, emission: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
        """Forward filter: P(state_t | obs_0..t) and scaling constants. Uniform initial state."""
        b = self._emission(obs) if emission is None else emission
        return forward_filter(b, self.trans)

    def _backward(self, b: np.ndarray, scale: np.ndarray) -> np.ndarray:
        return backward_pass(b, scale, self.trans)

    def fit(self, obs: np.ndarray, n_iter: int, tol: float = HMM_TOL) -> GaussianHMM:
        """Baum-Welch (EM) on the training window only. Smoothing here is in-sample, never used to trade."""
        k, d = self.means.shape
        last = -np.inf
        for _ in range(n_iter):
            b = self._emission(obs)
            alpha, scale = self.filter(obs, b)
            beta = self._backward(b, scale)
            gamma = alpha * beta
            gamma /= gamma.sum(axis=1, keepdims=True)
            xi = self.trans * (alpha[:-1].T @ (b[1:] * beta[1:] / scale[1:, None]))
            trans = np.maximum(xi / xi.sum(axis=1, keepdims=True), 1e-6)
            self.trans = trans / trans.sum(axis=1, keepdims=True)
            weight = np.maximum(gamma.sum(axis=0), 1e-9)
            self.means = (gamma.T @ obs) / weight[:, None]
            for s in range(k):
                diff = obs - self.means[s]
                self.covs[s] = (gamma[:, s, None] * diff).T @ diff / weight[s] + HMM_COV_FLOOR * np.eye(d)
            loglik = float(np.log(scale).sum())
            if abs(loglik - last) < tol * max(1.0, abs(loglik)):
                break
            last = loglik
        if not (np.all(np.isfinite(self.means)) and np.all(np.isfinite(self.covs)) and np.all(np.isfinite(self.trans))):
            raise FloatingPointError("HMM fit diverged")
        return self


def hmm_observations(frame: pl.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """(daily log return, log 21-bar EWM vol) per row, causal; plus finite-row mask."""
    out = frame.select(
        log_return("close").cast(pl.Float64).alias("r"),
        realized_vol("close", 21).log().cast(pl.Float64).alias("v"),
    ).fill_null(np.nan).to_numpy().astype(np.float64)
    out[~np.isfinite(out)] = np.nan
    return out, np.isfinite(out).all(axis=1)


def hmm_regime(frame: pl.DataFrame, n_states: int, *, refit_every: int = REFIT_EVERY) -> np.ndarray:
    """Exposure = forward-filtered P(bull state | data <= t), bull = highest mean return in the fit.

    If even the bull state has a non-positive mean return in the training window, stay flat.
    """
    obs, valid = hmm_observations(frame)
    n = frame.height
    exposure = np.zeros(n)
    model: GaussianHMM | None = None
    for fit_at in range(0, n, refit_every):
        idx = np.arange(max(0, fit_at - HMM_WINDOW + 1), fit_at + 1)
        idx = idx[valid[idx]]
        if len(idx) < HMM_MIN_TRAIN:
            continue
        seg_end = min(n, fit_at + refit_every)
        mean, std = obs[idx].mean(axis=0), obs[idx].std(axis=0)
        std = np.where(std > 1e-12, std, 1.0)
        z_train = (obs[idx] - mean) / std
        try:
            if model is None or model.means.shape[0] != n_states:
                model = GaussianHMM.from_quantiles(z_train, n_states).fit(z_train, HMM_FIRST_ITER)
            else:
                model = GaussianHMM(model.means.copy(), model.covs.copy(), model.trans.copy())
                model = model.fit(z_train, HMM_WARM_ITER)
            run = np.arange(idx[0], seg_end)
            run = run[valid[run]]
            post, _ = model.filter(np.clip((obs[run] - mean) / std, -10, 10))
        except (np.linalg.LinAlgError, FloatingPointError, ValueError):
            model = None
            continue
        bull = int(np.argmax(model.means[:, 0]))
        if model.means[bull, 0] * std[0] + mean[0] <= 0:
            continue
        keep = run >= fit_at
        exposure[run[keep]] = post[keep, bull]
    return _quantize(np.where(np.isfinite(exposure), exposure, 0.0))


# ---------------------------------------------------------------- Bayesian drift (conjugate NIG)

BAYES_WINDOW = 252
BAYES_PRIOR_OBS = 252.0   # kappa0: prior on the drift worth one year of data, centred at 0
BAYES_ALPHA0 = 1.0
BAYES_BETA0 = 1e-8


def drift_posterior_prob(frame: pl.DataFrame, window: int = BAYES_WINDOW,
                         kappa0: float = BAYES_PRIOR_OBS) -> np.ndarray:
    """P(mu > 0 | last ``window`` daily log returns) under a Normal-Inverse-Gamma prior.

    Prior: mu | s2 ~ N(0, s2 / kappa0), s2 ~ IG(alpha0, beta0) (skeptical: zero drift).
    Posterior mu is Student-t with 2 alpha_n dof (>= 250 here); a normal CDF is used, whose error
    at that many degrees of freedom is < 1e-3. Warm-up rows -> NaN.
    """
    r = log_return("close")
    stats = frame.select(
        r.rolling_sum(window_size=window).alias("s"),
        (r * r).rolling_sum(window_size=window).alias("ss"),
    ).cast(pl.Float64).fill_null(np.nan).to_numpy()
    total, sq = stats[:, 0], stats[:, 1]
    nobs = float(window)
    xbar = total / nobs
    kappa_n = kappa0 + nobs
    mu_n = nobs * xbar / kappa_n
    alpha_n = BAYES_ALPHA0 + nobs / 2
    sse = np.maximum(sq - nobs * xbar * xbar, 0.0)
    beta_n = BAYES_BETA0 + 0.5 * sse + kappa0 * nobs * xbar * xbar / (2 * kappa_n)
    scale = np.sqrt(beta_n / (alpha_n * kappa_n))
    with np.errstate(divide="ignore", invalid="ignore"):
        z = np.where(scale > 0, mu_n / scale, np.where(np.isfinite(scale), 0.0, np.nan))
    erf = np.vectorize(math.erf, otypes=[np.float64])
    return np.where(np.isfinite(z), 0.5 * (1 + erf(np.nan_to_num(z) / math.sqrt(2))), np.nan)


def bayes_trend(frame: pl.DataFrame) -> np.ndarray:
    """Exposure = 2 * P(drift > 0) - 1 (clipped, quantized): size by posterior certainty of the trend."""
    return prob_to_exposure(drift_posterior_prob(frame), POSTERIOR_EDGE_SCALE)
