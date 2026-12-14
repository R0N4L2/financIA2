"""The accelerated paths (Numba kernels, process pool, shared registry) must give results that are
bit-for-bit identical to the plain-Python / sequential code. Never relax these to approx: a
"faster but slightly different" backtest would silently change validated signals."""
import importlib.util
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

pl = pytest.importorskip("polars")

from financia2.quant import accel, parallel  # noqa: E402
from financia2.quant.backtest import CostModel  # noqa: E402
from financia2.quant.ml import models as ml  # noqa: E402
from financia2.quant.study import run_study  # noqa: E402
from financia2.quant.walk_forward import build_registry, run_walk_forward  # noqa: E402

START = datetime(2018, 1, 1, tzinfo=UTC)
HAS_SKLEARN = importlib.util.find_spec("sklearn") is not None
needs_numba = pytest.mark.skipif(not accel.NUMBA_AVAILABLE, reason="numba no instalado (extra 'speed')")


def frame(n: int = 1400, seed: int = 7) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    regime = np.where((np.arange(n) // 200) % 2 == 0, 0.0012, -0.0004)
    log_ret = regime + 0.02 * rng.standard_t(4, n) / np.sqrt(2)
    close = 100 * np.exp(np.cumsum(log_ret))
    open_ = np.concatenate(([100.0], close[:-1])) * np.exp(rng.normal(0, 0.003, n))
    return pl.DataFrame({
        "timestamp": [START + timedelta(days=i) for i in range(n)],
        "open": open_, "high": np.maximum(open_, close) * 1.004, "low": np.minimum(open_, close) * 0.996,
        "close": close, "volume": np.full(n, 1e4),
    })


def random_hmm_inputs(n: int, k: int, seed: int) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    b = rng.random((n, k)) ** 3
    b[n // 3] = 0.0  # an all-zero emission row exercises the 1e-300 guard
    trans = rng.random((k, k)) + np.eye(k) * 5
    return b, trans / trans.sum(axis=1, keepdims=True)


@needs_numba
@pytest.mark.parametrize("k", [1, 2, 3])
def test_compiled_hmm_kernels_are_bit_identical(k):
    b, trans = random_hmm_inputs(700, k, seed=k)
    alpha_py, scale_py = ml._forward_kernel(b.tolist(), trans.tolist())
    alpha_nb, scale_nb = ml._forward_array(b, trans)
    np.testing.assert_array_equal(alpha_nb, np.asarray(alpha_py))
    np.testing.assert_array_equal(scale_nb, np.asarray(scale_py))
    beta_py = ml._backward_kernel(b.tolist(), list(scale_py), trans.tolist())
    np.testing.assert_array_equal(ml._backward_array(b, scale_nb, trans), np.asarray(beta_py))


def test_more_than_three_states_keep_the_python_kernel():
    # Python >= 3.12 sums floats with compensation in the generic branch: not reproduced in Numba.
    b, trans = random_hmm_inputs(300, 4, seed=4)
    alpha_py, scale_py = ml._forward_kernel(b.tolist(), trans.tolist())
    alpha, scale = ml.forward_filter(b, trans)
    np.testing.assert_array_equal(alpha, np.asarray(alpha_py))
    np.testing.assert_array_equal(ml.backward_pass(b, scale, trans),
                                  np.asarray(ml._backward_kernel(b.tolist(), list(scale_py), trans.tolist())))


@needs_numba
@pytest.mark.parametrize("n_states", [2, 3])
def test_hmm_regime_same_with_and_without_numba(monkeypatch, n_states):
    data = frame()
    fast = ml.hmm_regime(data, n_states)
    monkeypatch.setattr(ml, "NUMBA_AVAILABLE", False)
    np.testing.assert_array_equal(ml.hmm_regime(data, n_states), fast)


@pytest.fixture
def pool(monkeypatch):
    """Force the real process pool (spawn, 2 workers) even on tiny inputs."""
    parallel.shutdown()
    monkeypatch.setattr(parallel, "_DISABLED", False)
    monkeypatch.setattr(parallel, "MIN_PARALLEL_TASKS", 2)
    monkeypatch.setenv("FINANCIA2_WORKERS", "2")
    yield
    parallel.shutdown()


FITS = [ml._logistic_fit] + ([ml._gbm_fit] if HAS_SKLEARN else [])


@pytest.mark.parametrize("fit", FITS, ids=lambda f: f.__name__)
def test_process_pool_refits_identical_to_sequential(pool, fit):
    data = frame()
    sequential = ml.rolling_fit_predict(data, 5, fit, parallel=False)
    in_pool = ml.rolling_fit_predict(data, 5, fit, parallel=True)
    assert parallel._POOL is not None and not parallel._DISABLED, "the pool was not actually used"
    np.testing.assert_array_equal(in_pool, sequential)
    assert np.isfinite(sequential).any()


def _square(x: int) -> int:
    return x * x


def test_pool_keeps_order_and_falls_back_when_unpicklable(pool):
    assert parallel.ordered_map(_square, range(50)) == [x * x for x in range(50)]
    assert parallel.ordered_map(lambda x: x + 1, range(30)) == list(range(1, 31))  # lambda: no pickle
    assert not parallel._DISABLED  # rejected before submission: the pool stays healthy
    assert parallel.ordered_map(_square, range(40)) == [x * x for x in range(40)]


def test_pool_is_off_for_library_use_by_default(monkeypatch):
    monkeypatch.delenv("FINANCIA2_WORKERS", raising=False)
    monkeypatch.setattr(parallel, "_ENABLED", False)
    assert not parallel.enabled()
    parallel.shutdown()
    assert parallel.ordered_map(_square, range(100)) == [x * x for x in range(100)]
    assert parallel._POOL is None


def test_shared_registry_gives_same_walk_forward():
    data = frame()
    costs = CostModel(10, 5)
    kwargs = dict(bars_per_year=365, costs=costs, train_bars=500, test_bars=126, holdout_fraction=0.15)
    registry = build_registry(data, costs)
    for universe in (["tsmom", "trend_ensemble"], ["ema_cross", "donchian_breakout", "rsi_reversion"]):
        fresh = run_walk_forward(data, strategies=universe, **kwargs)
        reused = run_walk_forward(data, strategies=universe, precomputed=registry, **kwargs)
        assert fresh.summary() == reused.summary()
        np.testing.assert_array_equal(fresh.oos_returns, reused.oos_returns)
    with pytest.raises(ValueError, match="registro precalculado"):
        run_walk_forward(data, strategies=["tsmom"], precomputed=build_registry(data, CostModel(0, 0)), **kwargs)
    with pytest.raises(ValueError, match="registro precalculado"):
        run_walk_forward(data.tail(1300), strategies=["tsmom"], precomputed=registry, **kwargs)


def test_study_reuses_registry_without_changing_results(monkeypatch):
    frames = {"BTC/USD": frame(seed=1), "ETH/USD": frame(seed=2)}
    kwargs = dict(asset_class_of=lambda s: "crypto", bars_per_year_of=lambda s: 365, costs=CostModel(10, 5),
                  train_bars=500, test_bars=126, holdout_fraction=0.15, universes=("timing", "robust", "all"))
    shared = run_study(frames, **kwargs)

    import financia2.quant.study as study

    original = study.run_walk_forward
    monkeypatch.setattr(study, "run_walk_forward", lambda *a, precomputed=None, **k: original(*a, **k))
    assert run_study(frames, **kwargs) == shared


def test_live_candidate_keeps_its_bias():
    data = frame()
    result = run_walk_forward(data, bars_per_year=365, costs=CostModel(10, 5), train_bars=500, test_bars=126)
    live = result.live_candidate
    np.testing.assert_array_equal(live.bias, live.spec.bias(data, live.params))
