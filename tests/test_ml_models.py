import importlib.util
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

pl = pytest.importorskip("polars")

from financia2.quant import strategies
from financia2.quant.ml import features as ml_features
from financia2.quant.ml import models as ml

START = datetime(2018, 1, 1, tzinfo=UTC)
CUT = 950

FAMILIES = [
    ("ml_logistic", ml.ml_logistic, [{"horizon": 5}, {"horizon": 21}], None),
    ("ml_gbm", ml.ml_gbm, [{"horizon": 5}, {"horizon": 21}], "sklearn"),
    ("hmm_regime", ml.hmm_regime, [{"n_states": 2}, {"n_states": 3}], None),
    ("bayes_trend", ml.bayes_trend, [{}], None),
]


def make_frame(log_ret: np.ndarray, seed: int = 0) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    n = len(log_ret)
    close = 100 * np.exp(np.cumsum(log_ret))
    open_ = np.concatenate(([100.0], close[:-1])) * np.exp(rng.normal(0, 0.002, n))
    return pl.DataFrame({
        "timestamp": [START + timedelta(days=i) for i in range(n)],
        "open": open_,
        "high": np.maximum(open_, close) * 1.004,
        "low": np.minimum(open_, close) * 0.996,
        "close": close,
        "volume": np.full(n, 1e4),
    })


def regime_frame(n: int = 1200, seed: int = 7, drift: float = 0.0006) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    regime = np.where((np.arange(n) // 200) % 2 == 0, drift * 3, -drift)
    return make_frame(regime + rng.normal(0, 0.02, n), seed)


def perturb_after(frame: pl.DataFrame, k: int) -> pl.DataFrame:
    factor = pl.when(pl.int_range(pl.len()) >= k).then(1.5).otherwise(1.0)
    return frame.with_columns([(pl.col(c) * factor).alias(c) for c in ("open", "high", "low", "close")])


def _maybe_skip(module: str | None) -> None:
    if module is not None:
        pytest.importorskip(module)


@pytest.mark.parametrize(("name", "func", "grid", "module"), FAMILIES, ids=[f[0] for f in FAMILIES])
def test_ml_family_is_causal_bounded_and_deterministic(name, func, grid, module):
    _maybe_skip(module)
    frame = regime_frame()
    changed = perturb_after(frame, CUT)
    for params in grid:
        base = func(frame, **params)
        assert base.shape == (frame.height,) and np.all(np.isfinite(base))
        assert base.min() >= 0.0 and base.max() <= 1.0
        assert np.allclose(base / strategies.EXPOSURE_STEP, np.round(base / strategies.EXPOSURE_STEP))
        assert np.any(base[:CUT] > 0), f"{name}{params}: vacuous test, never invested before the cut"
        assert np.array_equal(base[:CUT], func(changed, **params)[:CUT]), f"{name}{params} looks ahead"
        assert np.array_equal(base, func(frame, **params)), f"{name}{params} is not deterministic"


def test_warm_up_is_flat_and_short_series_do_not_fail():
    frame = regime_frame(300)
    for _, func, grid, module in FAMILIES:
        if module is not None and importlib.util.find_spec(module) is None:
            continue
        for out in (func(frame, **p) for p in grid):
            assert out.shape == (300,) and np.all(np.isfinite(out))
            assert np.all(out[:200] == 0.0)


def test_exposure_step_matches_strategies():
    assert ml.EXPOSURE_STEP == strategies.EXPOSURE_STEP
    p = np.array([np.nan, 0.3, 0.5, 0.56, 0.6, 0.9])
    assert ml.prob_to_exposure(p, ml.PREDICTIVE_EDGE_SCALE).tolist() == [0.0, 0.0, 0.0, 0.5, 1.0, 1.0]


@pytest.mark.parametrize("horizon", [5, 21])
def test_training_indices_are_purged_and_embargoed(horizon):
    usable = np.ones(3000, dtype=bool)
    usable[:252] = False
    usable[1700:1710] = False
    for fit_at in range(0, 3000, 63):
        idx = ml_features.training_indices(fit_at, horizon, ml.EMBARGO, ml.TRAIN_WINDOW, usable)
        if len(idx) == 0:
            continue
        assert np.all(idx + horizon <= fit_at - ml.EMBARGO)          # labels realised before the fit
        assert idx.max() == fit_at - horizon - ml.EMBARGO or not usable[fit_at - horizon - ml.EMBARGO]
        assert idx.min() >= fit_at - horizon - ml.EMBARGO - ml.TRAIN_WINDOW + 1
        assert np.all(usable[idx])


def test_fits_never_see_labels_from_the_future():
    """Every (X, y) handed to a fit at T is identical when all prices after T change."""
    frame = regime_frame()
    horizon = 21

    def spy(store):
        def fit(x, y):
            store.append((x.copy(), y.copy()))
            return lambda z: np.full(len(z), 0.5)
        return fit

    base, changed = [], []
    ml.rolling_fit_predict(frame, horizon, spy(base))
    ml.rolling_fit_predict(perturb_after(frame, CUT), horizon, spy(changed))
    _, valid = ml_features.causal_features(frame)
    n_before = sum(
        1 for t in range(0, CUT, ml.REFIT_EVERY)
        if len(ml_features.training_indices(t, horizon, ml.EMBARGO, ml.TRAIN_WINDOW, valid)) >= ml.MIN_TRAIN
    )
    assert n_before >= 3
    for (xa, ya), (xb, yb) in zip(base[:n_before], changed[:n_before], strict=True):
        assert np.array_equal(xa, xb) and np.array_equal(ya, yb)
        assert abs(xa.mean(axis=0)).max() < 1e-9  # standardized with this window's own statistics


def test_forward_label_unknown_at_the_end():
    y = ml_features.forward_up_label(np.array([1.0, 2.0, 1.5, 3.0]), 2)
    assert y[:2].tolist() == [1.0, 1.0] and np.isnan(y[2:]).all()


def test_logistic_follows_a_strong_drift():
    rng = np.random.default_rng(3)
    frame = make_frame(0.003 + rng.normal(0, 0.01, 1500))
    exposure = ml.ml_logistic(frame, horizon=5)
    assert exposure[-500:].mean() >= 0.75


def test_logistic_does_not_beat_chance_on_noise():
    accuracies = []
    for seed in (11, 12, 13):
        rng = np.random.default_rng(seed)
        frame = make_frame(rng.normal(0, 0.015, 2500), seed)
        prob = ml.rolling_fit_predict(frame, 5, ml._logistic_fit)
        label = ml_features.forward_up_label(frame.get_column("close").to_numpy(), 5)
        ok = np.isfinite(prob) & np.isfinite(label)
        assert ok.sum() > 1000
        accuracies.append(np.mean((prob[ok] > 0.5) == (label[ok] == 1.0)))
    assert 0.44 <= float(np.mean(accuracies)) <= 0.56


def test_hmm_tracks_volatility_regimes():
    rng = np.random.default_rng(5)
    n = 2000
    bull = (np.arange(n) // 250) % 2 == 0
    log_ret = np.where(bull, rng.normal(0.002, 0.008, n), rng.normal(-0.002, 0.03, n))
    exposure = ml.hmm_regime(make_frame(log_ret), n_states=2)
    live = np.arange(n) >= 600
    assert exposure[live & bull].mean() > exposure[live & ~bull].mean() + 0.4


def test_bayes_trend_sizes_by_posterior_certainty():
    rng = np.random.default_rng(9)
    strong = ml.bayes_trend(make_frame(0.003 + rng.normal(0, 0.01, 800)))
    flat = ml.drift_posterior_prob(make_frame(rng.normal(0, 0.01, 800)))
    assert strong[-300:].mean() >= 0.75
    assert np.all(strong[:252] == 0.0)
    assert 0.0 < np.nanmean(flat) < 1.0 and np.isnan(flat[:252]).all()
