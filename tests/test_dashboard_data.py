import json
import math

import numpy as np
import pytest

pytest.importorskip("polars")
pytest.importorskip("duckdb")

from test_quant_signals import synthetic_ohlcv  # noqa: E402

from financia2.dashboard.data import load_dashboard_data  # noqa: E402
from financia2.execution.paper_broker import PaperBroker  # noqa: E402
from financia2.quant.backtest import CostModel  # noqa: E402
from financia2.quant.walk_forward import MAX_EQUITY_POINTS, run_walk_forward  # noqa: E402
from financia2.risk.engine import OrderIntent, RiskEngine, RiskLimits  # noqa: E402
from financia2.storage.duckdb_store import DuckDBStore  # noqa: E402

CONTRACT_KEYS = {"generated_at_utc", "mode", "signals", "portfolio", "history"}


@pytest.fixture(scope="module")
def wf_result():
    return run_walk_forward(synthetic_ohlcv(1600), bars_per_year=365, costs=CostModel(10, 5),
                            train_bars=500, test_bars=100, holdout_fraction=0.15)


def test_equity_curve_properties(wf_result):
    eq = wf_result.summary()["equity"]
    json.dumps(eq)  # strict JSON, no default=
    assert set(eq) == {"dates", "strategy", "benchmark", "holdout_start"}
    assert len(eq["dates"]) == len(eq["strategy"]) == len(eq["benchmark"]) <= MAX_EQUITY_POINTS
    assert eq["strategy"][0] == 1.0 and eq["benchmark"][0] == 1.0
    assert eq["holdout_start"] in eq["dates"]
    assert eq["dates"] == sorted(eq["dates"])
    assert len(set(eq["dates"])) == len(eq["dates"])

    curve = wf_result.equity
    # The full (non-downsampled) curve is longer than the cap, so downsampling actually happened.
    assert len(curve.timestamps) > MAX_EQUITY_POINTS
    assert eq["dates"][0] == curve.timestamps[0].date().isoformat()
    assert eq["dates"][-1] == curve.timestamps[-1].date().isoformat()
    strat, bench = curve.curves()
    expected = float(np.prod(1.0 + curve.strategy_returns))
    assert math.isclose(strat[-1], expected, rel_tol=1e-9)
    assert math.isclose(bench[-1], float(np.prod(1.0 + curve.benchmark_returns)), rel_tol=1e-9)
    assert eq["strategy"][-1] == pytest.approx(expected, abs=1e-6)  # 6-decimal rounding

    # OOS part compounds to the reported OOS total return; the holdout continues from there.
    hidx = curve.holdout_index
    assert math.isclose(strat[hidx - 1], 1.0 + wf_result.oos["total_return"], rel_tol=1e-9)
    assert math.isclose(strat[-1] / strat[hidx - 1], 1.0 + wf_result.holdout["total_return"], rel_tol=1e-9)


def test_dashboard_data_empty_db(tmp_path):
    store = DuckDBStore(tmp_path / "empty.duckdb", memory_limit="512MB", threads=1)
    data = load_dashboard_data(store)
    store.close()
    json.dumps(data)
    assert set(data) == CONTRACT_KEYS
    assert data["mode"] == "paper"
    assert data["signals"] == [] and data["history"] == []
    assert data["portfolio"] == {"account_id": "primary-paper", "balances": {}, "orders": []}


def _insert_signal(store, signal_id, symbol, status, created_at, bar_ts, extra=None):
    report = {"symbol": symbol, "timeframe": "1d", "bar_timestamp": bar_ts, "action": "COMPRAR",
              "direction": "CALL (alcista)", "status": status, "strategy": "ema_cross(fast=20)",
              "close": 100.0, "stop_price": None, **(extra or {})}
    store.execute(
        """INSERT INTO quant.signals (signal_id, symbol, asset_class, timeframe, bar_timestamp, action, direction,
               strategy, validated, close, report_json, created_at)
           VALUES (?, ?, 'crypto', '1d', CAST(? AS TIMESTAMPTZ), 'COMPRAR', 'CALL (alcista)', ?, ?, 100.0, ?,
                   CAST(? AS TIMESTAMPTZ))""",
        [signal_id, symbol, bar_ts, report["strategy"], status == "VALIDADA", json.dumps(report), created_at],
    )


def test_dashboard_data_latest_signal_and_orders(tmp_path, wf_result):
    store = DuckDBStore(tmp_path / "dash.duckdb", memory_limit="512MB", threads=1)
    _insert_signal(store, "s1", "BTC/USDT", "SOLO INFORMATIVA", "2026-01-01 10:00:00+00", "2025-12-31 00:00:00+00")
    _insert_signal(store, "s2", "BTC/USDT", "SOLO INFORMATIVA", "2026-01-02 10:00:00+00", "2026-01-01 00:00:00+00",
                   {"validation": wf_result.summary(), "marker": "latest"})
    _insert_signal(store, "s3", "SPY", "VALIDADA", "2026-01-01 09:00:00+00", "2025-12-31 00:00:00+00")
    broker = PaperBroker(store, RiskEngine(RiskLimits(max_order_notional=1000, max_position_fraction=0.5,
                                                      max_portfolio_exposure_fraction=0.8)),
                         fees_bps=10, slippage_bps=0)
    broker.initialize_balances({"USDT": 1000})
    assert broker.place_order(OrderIntent("BTC/USDT", "buy", 1, 100), portfolio_equity=1000,
                              gross_exposure=0)["status"] == "FILLED_PAPER"

    data = load_dashboard_data(store, history_limit=2)
    store.close()
    json.dumps(data)  # must work without default=
    assert set(data) == CONTRACT_KEYS

    signals = data["signals"]
    assert [s["symbol"] for s in signals] == ["SPY", "BTC/USDT"]  # VALIDADA first
    btc = signals[1]
    assert btc["marker"] == "latest"
    assert btc["created_at"].startswith("2026-01-02T10:00:00")
    assert btc["validation"]["equity"]["strategy"][0] == 1.0

    portfolio = data["portfolio"]
    assert portfolio["balances"]["BTC"] == 1
    assert portfolio["balances"]["USDT"] == pytest.approx(899.9)
    assert len(portfolio["orders"]) == 1
    order = portfolio["orders"][0]
    assert set(order) == {"created_at", "symbol", "side", "quantity", "fill_price", "notional", "fee", "status"}
    assert order["symbol"] == "BTC/USDT" and order["status"] == "FILLED_PAPER"
    assert isinstance(order["created_at"], str)

    history = data["history"]
    assert len(history) == 2
    assert set(history[0]) == {"symbol", "timeframe", "bar_timestamp", "action", "direction", "status",
                               "strategy", "created_at"}
    assert history[0]["created_at"] > history[1]["created_at"]  # newest first
    assert history[0]["bar_timestamp"].startswith("2026-01-01T00:00:00")
