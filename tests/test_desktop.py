"""App de escritorio: carteras, ejecución automática, puente con la ventana y tarea de Windows."""

from __future__ import annotations

import json
import sys
import threading
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from financia2 import jobs
from financia2.desktop import auto, portfolio, windows_task
from financia2.desktop.__main__ import page_html
from financia2.desktop.api import Api
from financia2.ops.brokers.base import AccountSnapshot, Position, Quote
from financia2.ops.brokers.local import LocalPaperBroker
from financia2.ops.factory import open_store
from financia2.ops.gate import AgentConfig, Gate, effective_limits, set_halt
from financia2.risk.engine import RiskEngine
from financia2.storage.duckdb_store import DuckDBStore


@pytest.fixture()
def settings(tmp_path, monkeypatch):
    for name in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY", "CRYPTO_TESTNET_API_KEY", "CRYPTO_TESTNET_SECRET",
                 "LIVE_TRADING", "FINANCIA2_EXCHANGE"):
        monkeypatch.delenv(name, raising=False)
    return {
        "trading": {"mode": "paper", "real_trading_enabled": False, "fees_bps": 10.0, "slippage_bps": 5.0},
        "risk": {"max_order_notional": 1000.0, "max_position_fraction": 0.10, "max_daily_loss_fraction": 0.02,
                 "max_portfolio_exposure_fraction": 0.8, "max_spread_bps": 50.0, "max_market_data_age_seconds": 30,
                 "max_position_cvar_fraction": 0.005},
        "storage": {"runtime_root": str(tmp_path / "rt"), "lake_root": str(tmp_path / "lake"),
                    "duckdb_path": str(tmp_path / "rt" / "f.duckdb"), "duckdb_memory_limit": "256MB",
                    "duckdb_threads": 1},
        "market_data": {"default_crypto_exchange": "binance", "crypto_watchlist": ["BTC/USDT", "ETH/USDT"],
                        "etf_watchlist": ["SPY"], "stock_watchlist": ["AAPL"]},
        "agent_trading": {"backends": {"crypto": "local", "us": "local"},
                          "risk_overrides": {"max_position_fraction": 0.05},
                          "trades_log": str(tmp_path / "trades.jsonl"), "alerts": False},
    }


@pytest.fixture()
def ready(settings):
    portfolio.ensure_schema(settings, open_store)
    auto.init_simulators(settings)
    return settings


@pytest.fixture()
def store(ready):
    s = open_store(ready)
    yield s
    s.close()


def _order(store, account, symbol, side, qty, price, fee, at):
    store.execute("""INSERT INTO trading.paper_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'FILLED_PAPER', '{}', ?)""",
                  [f"{account}-{at}", account, symbol, side, qty, price, price, qty * price, fee, at])


def _by_id(wallets):
    return {w["id"]: w for w in wallets}


# --- migración ------------------------------------------------------------------------------
def test_migration_backs_up_existing_database_once(settings):
    path = Path(settings["storage"]["duckdb_path"])
    DuckDBStore(path, "256MB", 1).close()
    backup = portfolio.ensure_schema(settings, open_store)
    assert backup and Path(backup).stat().st_size > 0
    assert portfolio.ensure_schema(settings, open_store) is None
    assert len(list(path.parent.glob("*.antes-app-*"))) == 1


def test_new_database_needs_no_backup(settings):
    assert portfolio.ensure_schema(settings, open_store) is None


# --- ganancias y pérdidas -------------------------------------------------------------------
def test_ledger_average_cost_includes_fees():
    out = portfolio.ledger_costs([("BTC/USDT", "buy", 1, 100, 1), ("BTC/USDT", "buy", 1, 200, 1),
                                  ("BTC/USDT", "sell", 1, 180, 2)])
    assert out["qty"]["BTC"] == 1 and out["cost"]["BTC"] == pytest.approx(151)
    assert out["realized"] == pytest.approx(178 - 151) and out["fees"] == 4


def test_simulated_wallet_pnl_matches_equity_minus_initial_cash(store, ready):
    _order(store, "agent-crypto", "BTC/USDT", "buy", 2, 100, 1, datetime(2026, 12, 1, tzinfo=UTC))
    _order(store, "agent-crypto", "BTC/USDT", "sell", 1, 130, 1, datetime(2026, 12, 2, tzinfo=UTC))
    cash = 10_000 - 201 + 129
    store.execute("UPDATE trading.paper_balances SET quantity=? WHERE account_id='agent-crypto' AND asset='USDT'",
                  [cash])
    store.execute("INSERT INTO trading.paper_balances(account_id, asset, quantity) VALUES ('agent-crypto','BTC',1)")
    portfolio.save_prices(store, {("crypto", "BTC"): (120.0, "t")}, datetime(2026, 12, 3, tzinfo=UTC))
    w = _by_id(portfolio.load_wallets(store, ready))["agent-crypto"]
    assert w["equity"] == pytest.approx(cash + 120)
    assert w["invested"] == pytest.approx(10_000)
    assert w["pnl"] == pytest.approx(w["equity"] - 10_000)
    assert w["realized"] + w["unrealized"] == pytest.approx(w["pnl"])


def test_missing_price_or_cost_is_unknown_not_zero(store, ready):
    portfolio.save_wallet(store, "Sin precio", [{"market": "crypto", "asset": "sol", "qty": 2, "avg_price": 10}])
    portfolio.save_wallet(store, "Sin coste", [{"market": "us", "asset": "AAPL", "qty": 1, "avg_price": None}])
    portfolio.save_prices(store, {("us", "AAPL"): (200.0, "t")}, datetime.now(UTC))
    wallets = {w["name"]: w for w in portfolio.load_wallets(store, ready)}
    assert wallets["Sin precio"]["equity"] is None and wallets["Sin precio"]["pnl"] is None
    assert wallets["Sin coste"]["equity"] == 200 and wallets["Sin coste"]["pnl"] is None


def test_real_and_simulated_totals_are_never_mixed(store, ready):
    portfolio.save_wallet(store, "Binance", [{"market": "crypto", "asset": "BTC", "qty": 1, "avg_price": 100},
                                             {"market": "cash", "asset": "usdt", "qty": 50}])
    portfolio.save_prices(store, {("crypto", "BTC"): (90.0, "t")}, datetime.now(UTC))
    wallets = portfolio.load_wallets(store, ready)
    portfolio.attach_history(store, wallets)
    t = portfolio.totals(wallets)
    assert t["propio"]["equity"] == 140 and t["propio"]["pnl"] == -10 and t["propio"]["invested"] == 150
    assert t["simulado"]["equity"] == 20_000 and t["simulado"]["pnl"] == 0


def test_newest_price_wins_between_quote_and_signal(store):
    old, new = datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 5, tzinfo=UTC)
    portfolio.save_prices(store, {("crypto", "BTC"): (1.0, "t")}, old)
    store.execute("""INSERT INTO quant.signals (signal_id, symbol, asset_class, timeframe, bar_timestamp, action,
        direction, strategy, validated, close, report_json) VALUES ('a','BTC/USDT','crypto','1d',?,'x','x','x',
        false, 2.0, '{}')""", [new])
    assert portfolio.load_prices(store)[("crypto", "BTC")] == (2.0, new)


def test_broker_account_uses_its_own_values(store, ready):
    snap = AccountSnapshot("alpaca_paper", "USD", 1200.0, 200.0, 200.0, (Position("SPY", 2, 1000.0, 450.0),))
    portfolio.save_broker_snapshot(store, "us", snap, datetime.now(UTC))
    w = _by_id(portfolio.load_wallets(store, ready, {"alpaca_paper"}))["alpaca_paper"]
    assert w["equity"] == 1200 and w["pnl"] == 100 and w["group"] == "simulado"
    assert "alpaca_paper" not in _by_id(portfolio.load_wallets(store, ready))


def test_daily_history_keeps_last_value_and_carries_forward(store, ready):
    def wallets(a, b):
        base = {"equity": 1.0, "group": "propio", "invested": 1.0}
        return [{"id": "a", "pnl": a, **base}, {"id": "b", "pnl": b, **base}]
    portfolio.record_day(store, wallets(1.0, None), date(2026, 12, 1))
    portfolio.record_day(store, wallets(2.0, 5.0), date(2026, 12, 1))
    portfolio.record_day(store, wallets(3.0, None), date(2026, 12, 2))
    ws = wallets(3.0, 5.0)
    portfolio.attach_history(store, ws)
    assert portfolio.totals(ws)["propio"]["history"] == [["2026-12-01", 7.0], ["2026-12-02", 8.0]]


# --- carteras manuales ----------------------------------------------------------------------
@pytest.mark.parametrize("holdings", [
    [], [{"market": "x", "asset": "BTC", "qty": 1}], [{"market": "crypto", "asset": "BTC", "qty": 0}],
    [{"market": "crypto", "asset": "BTC", "qty": "nan"}], [{"market": "crypto", "asset": "<b>", "qty": 1}],
    [{"market": "cash", "asset": "EUR", "qty": 1}], [{"market": "us", "asset": "SPY", "qty": 1, "avg_price": -3}],
    [{"market": "us", "asset": "SPY", "qty": 1}, {"market": "us", "asset": "spy", "qty": 1}],
])
def test_bad_holdings_are_rejected(holdings):
    with pytest.raises(ValueError):
        portfolio.clean_holdings(holdings)


def test_wallet_edit_and_archive_keep_data(store, ready):
    wid = portfolio.save_wallet(store, "A", [{"market": "us", "asset": "SPY", "qty": 1}])
    assert portfolio.save_wallet(store, "B", [{"market": "us", "asset": "SPY", "qty": 2}], wid) == wid
    portfolio.archive_wallet(store, wid)
    assert wid not in _by_id(portfolio.load_wallets(store, ready))
    assert store.fetchone("SELECT name FROM portfolio.wallets WHERE wallet_id=?", [wid]) == ("B",)
    with pytest.raises(ValueError):
        portfolio.save_wallet(store, "C", [{"market": "us", "asset": "SPY", "qty": 2}], wid)


# --- automático -----------------------------------------------------------------------------
def test_config_defaults_and_validation(settings):
    config = auto.load_config(settings)
    assert config == {"enabled": True, "hours": 6, "simulate": False, "symbols": ["BTC/USDT", "ETH/USDT", "SPY"]}
    assert auto.save_config(settings, {"hours": 12, "symbols": ["AAPL", "HACK"]})["symbols"] == ["AAPL"]
    for bad in ({"hours": 1}, {"symbols": []}, {"enabled": "no"}):
        with pytest.raises(ValueError):
            auto.save_config(settings, bad)
    Path(settings["storage"]["runtime_root"], "app_ajustes.json").write_text("{roto", encoding="utf-8")
    assert auto.load_config(settings)["simulate"] is False


def test_due_respects_frequency_and_retries_failures(settings):
    config, now = auto.load_config(settings), datetime.now(UTC)
    assert auto.due(settings, config)
    path = Path(settings["storage"]["runtime_root"], "app_ultima_ejecucion.json")
    jobs._write_json_atomic(path, {"ok": True, "finished_at": now.isoformat()})
    assert not auto.due(settings, config, now + timedelta(hours=5))
    assert auto.due(settings, config, now + timedelta(hours=6))
    jobs._write_json_atomic(path, {"ok": False, "finished_at": now.isoformat()})
    assert auto.due(settings, config, now + timedelta(minutes=31))
    assert not auto.due(settings, {**config, "enabled": False}, now + timedelta(days=9))


def _report(action="COMPRAR", status="VALIDADA", fraction=0.04, symbol="BTC/USDT"):
    return {"symbol": symbol, "action": action, "status": status, "suggested_fraction": fraction}


def _save_signal(store, report, minutes=0):
    stamp = datetime.now(UTC) - timedelta(hours=12) + timedelta(minutes=minutes)
    store.execute("""INSERT INTO quant.signals (signal_id, symbol, asset_class, timeframe, bar_timestamp, action,
        direction, strategy, validated, close, suggested_fraction, report_json)
        VALUES (?, ?, 'crypto', '1d', ?, ?, 'x', 's', ?, 100, ?, ?)""",
                  [stamp.isoformat(), report["symbol"], stamp, report["action"], report["status"] == "VALIDADA",
                   report["suggested_fraction"], json.dumps({"risk": {"cvar_99_1d_used": 0.05}})])


def _make_gate(settings, store):
    def quote(symbol):
        return Quote(symbol, 100.0, 100.1, 100.0, int(datetime.now(UTC).timestamp() * 1000), "fake")

    def make(market):
        limits = effective_limits(settings, AgentConfig.from_settings(settings).risk_overrides)
        broker = LocalPaperBroker(market, store, RiskEngine(limits), quote, initial_balances={"USDT": 10_000.0})
        return Gate(settings, store, broker, environ={})
    return make


def _simulate(settings, store, report, minutes=0):
    _save_signal(store, report, minutes)
    return auto.simulate_orders(settings, store, [report], _make_gate(settings, store))


def test_auto_simulator_buys_validated_then_holds_then_sells(store, ready):
    assert _simulate(ready, store, _report())[0] == {"symbol": "BTC/USDT", "side": "buy", "ok": True, "reason": None}
    assert _simulate(ready, store, _report("MANTENER"), 1) == []
    sold = _simulate(ready, store, _report("VENDER", "SOLO INFORMATIVA", 0.0), 2)
    assert sold == [{"symbol": "BTC/USDT", "side": "sell", "ok": True, "reason": None}]
    w = _by_id(portfolio.load_wallets(store, ready))["agent-crypto"]
    assert w["positions"] == [] and w["pnl"] < 0 and w["pnl"] == pytest.approx(w["equity"] - 10_000)


def test_auto_simulator_never_buys_informative_signals(store, ready):
    assert _simulate(ready, store, _report(status="SOLO INFORMATIVA")) == []
    assert _simulate(ready, store, _report(fraction=0.0), 1) == []


def test_auto_simulator_obeys_the_gate_and_the_pause(store, ready):
    set_halt(AgentConfig.from_settings(ready), "prueba")
    out = _simulate(ready, store, _report())
    assert out[0]["ok"] is False and out[0]["reason"] == "AGENT_HALTED"


def test_auto_simulator_ignores_broker_accounts(store, ready):
    ready["agent_trading"]["backends"]["crypto"] = "ccxt_testnet"
    assert auto.simulate_orders(ready, store, [_report()], lambda m: pytest.fail("no debe crear el broker")) == []


def _fake_signals(monkeypatch, reports, errors=()):
    def run(settings, symbols, *, on_report, **kw):
        for r in reports:
            on_report(r)
        return jobs.JobResult(ok=len(reports), errors=list(errors))
    monkeypatch.setattr(auto.jobs, "run_signals", run)
    monkeypatch.setattr(auto.portfolio, "fetch_quotes", lambda assets, settings: ({}, []))


def test_run_once_records_result_and_does_not_trade_by_default(ready, monkeypatch):
    _fake_signals(monkeypatch, [_report()], ["ETH/USDT: sin red"])
    monkeypatch.setattr(auto, "simulate_orders", lambda *a, **k: pytest.fail("apagado por defecto"))
    result = auto.run_once(ready, log=lambda _: None)
    assert result["ok"] and result["errors"] == ["ETH/USDT: sin red"]
    assert auto.last_run(ready)["finished_at"] == result["finished_at"]


def test_run_once_with_everything_failing_is_not_ok(ready, monkeypatch):
    _fake_signals(monkeypatch, [], ["BTC/USDT: sin red"])
    assert auto.run_once(ready, log=lambda _: None)["ok"] is False


# --- puente y página ------------------------------------------------------------------------
def _wait_idle(api):
    assert api._job_lock.acquire(timeout=10)
    api._job_lock.release()


def test_api_state_is_json_and_wallet_roundtrip(ready):
    api = Api(ready, runner=lambda s, log: {}, refresher=lambda s: [])
    saved = api.guardar_cartera({"name": "Binance", "holdings": [{"market": "crypto", "asset": "BTC", "qty": "0.5",
                                                                 "avg_price": "100"}]})
    assert saved["ok"]
    _wait_idle(api)
    state = api.estado()
    assert state["ok"] and json.loads(json.dumps(state, allow_nan=False))["wallets"][0]["name"] == "Binance"
    assert api.quitar_cartera(saved["id"])["ok"]
    assert api.guardar_cartera({"name": "", "holdings": []})["ok"] is False


def test_api_runs_one_job_at_a_time_and_survives_errors(ready):
    release = threading.Event()

    def runner(settings, log):
        release.wait(5)
        raise RuntimeError("detalle interno")
    api = Api(ready, runner=runner, refresher=lambda s: [])
    assert api.analizar()["started"] is True and api.analizar()["started"] is False
    release.set()
    _wait_idle(api)
    assert "detalle interno" not in " ".join(api.progreso()["messages"]) and api.progreso()["messages"]


def test_api_pause_and_resume(ready):
    api = Api(ready)
    api.pausar()
    assert api.estado()["halt"]
    api.reanudar()
    assert api.estado()["halt"] is None


def test_page_loads_nothing_from_the_network():
    html = page_html()
    assert "DASHBOARD_CSS" not in html and "default-src 'none'" in html
    assert "src=" not in html.replace("img-src", "") and "@import" not in html
    assert len(html.encode()) < 1_500_000  # WebView2 admite 2 MB en NavigateToString


# --- tarea de Windows -----------------------------------------------------------------------
def test_task_xml_is_limited_to_the_user_and_works_on_battery(tmp_path):
    xml = windows_task.task_xml(tmp_path / "python.exe", tmp_path / "Mis & cosas", datetime(2026, 12, 28))
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    root = ET.fromstring(xml.split("\n", 1)[1])
    assert root.findtext(".//t:RunLevel", namespaces=ns) == "LeastPrivilege"
    assert root.findtext(".//t:DisallowStartIfOnBatteries", namespaces=ns) == "false"
    assert root.findtext(".//t:WorkingDirectory", namespaces=ns).endswith("Mis & cosas")


@pytest.mark.skipif(sys.platform != "win32", reason="Programador de tareas de Windows")
def test_task_is_created_and_removed_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(windows_task, "TASK_NAME", f"FinancIA2 prueba {tmp_path.name}")
    windows_task.install(tmp_path)
    try:
        assert windows_task.installed()
    finally:
        windows_task.remove()
    assert not windows_task.installed()
