from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

pl = pytest.importorskip("polars")

from financia2.data.quality import drop_incomplete_last_bar, quality_report, reconcile_ohlc_rounding  # noqa: E402
from financia2.quant.backtest import (  # noqa: E402
    CostModel,
    bar_returns,
    compute_metrics,
    deflated_sharpe,
    positions_from_bias,
    probabilistic_sharpe,
    trade_returns,
)
from financia2.quant.indicators import add_indicator_snapshot  # noqa: E402
from financia2.quant.strategies import STRATEGIES  # noqa: E402
from financia2.quant.walk_forward import PromotionCriteria, run_walk_forward  # noqa: E402

START = datetime(2018, 1, 1, tzinfo=UTC)


def synthetic_ohlcv(n: int = 1600, seed: int = 7, drift: float = 0.0004) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    regime = np.where((np.arange(n) // 200) % 2 == 0, drift * 3, -drift)
    log_ret = regime + rng.normal(0, 0.02, n)
    close = 100 * np.exp(np.cumsum(log_ret))
    open_ = np.concatenate(([100.0], close[:-1])) * np.exp(rng.normal(0, 0.003, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.006, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.006, n)))
    return pl.DataFrame({
        "timestamp": [START + timedelta(days=i) for i in range(n)],
        "open": open_, "high": high, "low": low, "close": close,
        "volume": rng.uniform(1e3, 1e4, n),
    }).with_columns(pl.col("timestamp").dt.cast_time_unit("ms"))


def _perturb_after(frame: pl.DataFrame, k: int) -> pl.DataFrame:
    factor = pl.when(pl.int_range(pl.len()) >= k).then(1.5).otherwise(1.0)
    cols = [c for c in ("open", "high", "low", "close", "ref_close") if c in frame.columns]
    return frame.with_columns([(pl.col(c) * factor).alias(c) for c in cols])


def with_reference(frame: pl.DataFrame, seed: int = 11) -> pl.DataFrame:
    ref = synthetic_ohlcv(frame.height, seed=seed).get_column("close")
    return frame.with_columns(ref.alias("ref_close"))


def test_indicators_are_causal():
    frame = synthetic_ohlcv(400)
    base = add_indicator_snapshot(frame)
    changed = add_indicator_snapshot(_perturb_after(frame, 300))
    cols = ["ema_20", "ema_50", "sma_200", "rsi_14", "atr_14", "macd", "macd_signal"]
    assert base.head(300).select(cols).equals(changed.head(300).select(cols))


@pytest.mark.parametrize("name", list(STRATEGIES))
def test_strategies_have_no_lookahead(name):
    spec = STRATEGIES[name]
    if spec.optional_module:
        pytest.importorskip(spec.optional_module)
    frame = with_reference(synthetic_ohlcv(1200))
    changed = _perturb_after(frame, 950)
    for params in spec.candidates():
        base = spec.bias(frame, params)
        assert np.array_equal(base[:950], spec.bias(changed, params)[:950])
        assert base.shape == (frame.height,) and np.all(np.isfinite(base))
        assert base.min() >= -1 and base.max() <= 1


def test_backtest_executes_next_open_and_charges_costs():
    open_ = np.array([100.0, 110.0, 121.0, 121.0])
    close = np.array([105.0, 115.0, 120.0, 130.0])
    bias = np.array([1, 1, 0, 0])
    held = positions_from_bias(bias)
    assert held.tolist() == [0, 1, 1, 0]
    costs = CostModel(fees_bps=10, slippage_bps=0)
    r = bar_returns(open_, close, held, costs)
    assert r[0] == pytest.approx(0.0)
    assert r[1] == pytest.approx((1 - 0.001) * (115 / 110) - 1)       # entry at open + intrabar
    assert r[2] == pytest.approx((121 / 115) * (120 / 121) - 1)       # gap + intrabar, no turnover
    assert r[3] == pytest.approx((121 / 120) * (1 - 0.001) - 1)       # gap then exit at open
    trades = trade_returns(r, held)
    assert len(trades) == 1
    assert trades[0] == pytest.approx((1 + r[1]) * (1 + r[2]) * (1 + r[3]) - 1)


def test_metrics_drawdown_and_psr():
    r = np.array([0.1, -0.5, 0.2])
    m = compute_metrics(r, np.ones(3), 252)
    assert m.max_drawdown == pytest.approx(-0.5)
    rng = np.random.default_rng(1)
    good = rng.normal(0.002, 0.01, 1000)
    assert probabilistic_sharpe(good) > 0.95
    assert deflated_sharpe(good, [0.0, 0.05, 0.1, 0.2]) < probabilistic_sharpe(good)


def test_walk_forward_holdout_is_untouched():
    frame = synthetic_ohlcv(1600)
    kwargs = dict(bars_per_year=365, costs=CostModel(), train_bars=500, test_bars=100, holdout_fraction=0.15)
    a = run_walk_forward(frame, **kwargs)
    holdout_start = int(1600 * 0.85)
    b = run_walk_forward(_perturb_after(frame, holdout_start + 5), **kwargs)
    assert [f["selected"] for f in a.folds] == [f["selected"] for f in b.folds]
    assert a.oos == b.oos
    assert a.selected_for_holdout == b.selected_for_holdout
    assert a.n_trials == sum(1 for s in STRATEGIES.values() if s.available(frame) for _ in s.candidates())
    assert "cross_asset_riskoff" not in a.universe  # needs a reference market
    assert 1 <= a.effective_trials <= a.n_trials


def test_walk_forward_rejects_insufficient_data():
    with pytest.raises(ValueError, match="insuficientes"):
        run_walk_forward(synthetic_ohlcv(300), bars_per_year=365, costs=CostModel(), train_bars=500, test_bars=100)


def test_promotion_gate_rejects_missing_metrics():
    failures = PromotionCriteria().evaluate({"psr": None, "sharpe": None, "trades": 0}, {}, {"sharpe": None})
    assert len(failures) == 5  # PSR, DSR, Sharpe, holdout, trades


def test_incomplete_bar_dropped_and_rounding_reconciled():
    frame = synthetic_ohlcv(5)
    now = frame["timestamp"][-1] + timedelta(hours=12)
    assert drop_incomplete_last_bar(frame, "1d", now).height == 4
    bad = frame.with_columns((pl.max_horizontal("open", "close") * (1 - 1e-6)).alias("high"))
    fixed = reconcile_ohlc_rounding(bad)
    assert (fixed["high"] >= pl.Series(np.maximum(bad["open"], bad["close"]))).all()
    report = quality_report(frame, "1d", now=frame["timestamp"][-1] + timedelta(days=30))
    assert report.stale


def test_signal_pipeline_persists(tmp_path):
    pytest.importorskip("duckdb")
    from financia2.data.lake import MedallionLake
    from financia2.signals import service
    from financia2.storage.duckdb_store import DuckDBStore

    frame = synthetic_ohlcv(1600)
    now = frame["timestamp"][-1] + timedelta(days=1, hours=1)
    settings = {"research": {"final_test_fraction": 0.15}, "trading": {"fees_bps": 10, "slippage_bps": 5},
                "risk": {"max_position_fraction": 0.1}, "market_data": {}}
    clean = service.prepare_frame(frame, "1d", now)
    report = service.build_signal(clean, symbol="SYN/USDT", asset_class="crypto", timeframe="1d",
                                  settings=settings, now=now, train_bars=500, test_bars=100)
    assert report["action"] in {"COMPRAR", "VENDER", "MANTENER", "NO OPERAR"}
    assert report["paper_only"] is True
    assert 0 <= report["suggested_fraction"] <= 0.1
    if report["status"] != "VALIDADA":
        assert report["suggested_fraction"] == 0
    store = DuckDBStore(tmp_path / "s.duckdb", memory_limit="512MB", threads=1)
    lake = MedallionLake(tmp_path / "lake")
    service.ingest(frame, clean, lake, symbol="SYN/USDT", asset_class="crypto", timeframe="1d",
                   source="test", venue="synthetic")
    service.persist_signal(report, store, lake)
    assert store.fetchone("SELECT count(*) FROM quant.signals")[0] == 1
    assert store.fetchone("SELECT count(*) FROM quant.experiments")[0] == 1
    store.close()


class _FakeExchange:
    """Venue that has no candles before a listing date and caps pages at 300 bars."""
    DAY = 86_400_000

    def __init__(self, now_ms: int, listed_ms: int):
        self.now, self.listed = now_ms, listed_ms

    def parse_timeframe(self, timeframe):
        return 86_400

    def milliseconds(self):
        return self.now

    def fetch_ohlcv(self, symbol, timeframe, since, limit):
        start = max(since, self.listed)
        end = min(since + 300 * self.DAY, self.now)
        start = -(-start // self.DAY) * self.DAY
        return [[t, 1.0, 1.0, 1.0, 1.0, 1.0] for t in range(start, end, self.DAY)]


def test_ccxt_history_skips_windows_before_listing():
    from financia2.data.providers.ccxt_provider import CCXTMarketDataProvider

    day = _FakeExchange.DAY
    now = 20_000 * day
    listed = now - 900 * day
    provider = CCXTMarketDataProvider(exchange=_FakeExchange(now, listed))
    frame = provider.fetch_ohlcv_history("NEW/USD", "1d", bars=2500)
    assert frame.height == 900
    assert frame["timestamp"].is_sorted()


def test_fractional_exposure_pays_costs_on_exposure_change():
    from financia2.quant.backtest import positions_from_bias as pfb

    held = pfb(np.array([0.5, 1.0, -1.0, 0.0]))
    assert held.tolist() == [0.0, 0.5, 1.0, 0.0]  # clipped to [0, 1], shifted one bar
    open_ = np.array([100.0, 100.0, 100.0, 100.0])
    close = np.array([100.0, 110.0, 110.0, 100.0])
    r = bar_returns(open_, close, held, CostModel(fees_bps=10, slippage_bps=0))
    assert r[1] == pytest.approx((1 - 0.5 * 0.001) * (1 + 0.5 * 0.10) - 1)
    trades = trade_returns(r, held)
    assert len(trades) == 1  # scaling in is one episode, not two trades


def test_effective_trials_and_expected_max():
    from financia2.quant.backtest import effective_trials, expected_max_sharpe

    rng = np.random.default_rng(3)
    iid = rng.normal(size=(5000, 6))
    assert effective_trials(iid) == pytest.approx(6, rel=0.05)
    same = np.repeat(rng.normal(size=(5000, 1)), 6, axis=1)
    assert effective_trials(same) == pytest.approx(1, rel=1e-6)
    sharpes = [0.01, 0.02, 0.03, 0.04]
    assert expected_max_sharpe(sharpes, 10) > expected_max_sharpe(sharpes, 2) > 0


def test_benjamini_hochberg_matches_hand_computation():
    from financia2.quant.study import benjamini_hochberg

    p = {"a": 0.01, "b": 0.03, "c": 0.04, "d": 0.041, "e": 0.2, "f": 0.5}
    assert benjamini_hochberg(p, q=0.10) == {"a", "b", "c", "d"}
    assert benjamini_hochberg({"a": 0.5, "b": 0.9}, q=0.10) == set()


def test_reference_join_uses_only_known_closes():
    from financia2.quant.study import attach_reference

    frame = synthetic_ohlcv(10)
    ref = synthetic_ohlcv(10, seed=5).with_columns(pl.col("timestamp") + timedelta(hours=5))
    joined = attach_reference(frame, ref)
    assert joined["ref_close"][0] is None  # first reference close comes 5 hours later
    assert joined["ref_close"][1] == pytest.approx(ref["close"][0])


def test_walk_forward_counts_every_registered_strategy_as_a_trial():
    from financia2.quant.strategies import UNIVERSES
    from financia2.quant.walk_forward import DEFAULT_UNIVERSE, EXTRA_SELECTION_PROCEDURES

    frame = with_reference(synthetic_ohlcv(2000))
    kwargs = dict(bars_per_year=365, costs=CostModel(), train_bars=600, test_bars=100)
    narrow = run_walk_forward(frame, strategies=["tsmom"], **kwargs)
    assert narrow.universe == ["tsmom"]
    available = [s for s in STRATEGIES.values() if s.available(frame)]
    assert narrow.n_trials == sum(1 for s in available for _ in s.candidates())
    assert narrow.effective_trials >= len(available) + EXTRA_SELECTION_PROCEDURES
    default = run_walk_forward(frame, **kwargs)
    assert set(default.universe) == set(UNIVERSES[DEFAULT_UNIVERSE])
    assert default.oos_returns.size == default.oos_span[1] - default.oos_span[0]


def test_live_signal_reports_fractional_exposure():
    from financia2.signals import service

    frame = synthetic_ohlcv(2000)
    now = frame["timestamp"][-1] + timedelta(days=1, hours=1)
    settings = {"research": {"final_test_fraction": 0.15}, "trading": {"fees_bps": 10, "slippage_bps": 5},
                "risk": {"max_position_fraction": 0.1}, "market_data": {}}
    report = service.build_signal(frame, symbol="SYN/USD", asset_class="crypto", timeframe="1d",
                                  settings=settings, now=now, train_bars=600, test_bars=100,
                                  reference=synthetic_ohlcv(2000, seed=9))
    assert 0.0 <= report["target_exposure"] <= 1.0
    assert (report["target_exposure"] > 0) == (report["action"] in {"COMPRAR", "MANTENER"})
    assert report["strategy_universe"] == "robust"
    assert "cross_asset_riskoff" in report["validation"]["strategy_universe"]
    assert report["direction"] in {"CALL (alcista)", "PUT (bajista)", "NEUTRAL"}
