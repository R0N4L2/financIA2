"""Control pre-trade del agente: guard, pausa, señal validada, Risk Engine, jurado, idempotencia, bitácora."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from financia2.ops import audit, jury
from financia2.ops.brokers.base import AccountSnapshot, Position, Quote
from financia2.ops.brokers.local import LocalPaperBroker
from financia2.ops.gate import AgentConfig, Gate, client_order_id, effective_limits, set_halt
from financia2.ops.guard import assert_paper_only, live_requests
from financia2.ops.limits import apply_thread_limits, thread_count
from financia2.ops.output import ToolError
from financia2.risk.engine import RiskEngine
from financia2.storage.duckdb_store import DuckDBStore

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def _settings(tmp_path, **agent):
    return {
        "trading": {"mode": "paper", "real_trading_enabled": False, "fees_bps": 10.0, "slippage_bps": 5.0},
        "risk": {"max_order_notional": 1000.0, "max_position_fraction": 0.10, "max_daily_loss_fraction": 0.02,
                 "max_portfolio_exposure_fraction": 0.8, "max_spread_bps": 50.0, "max_market_data_age_seconds": 30,
                 "max_position_cvar_fraction": 0.005},
        "storage": {"runtime_root": str(tmp_path / "runtime")},
        "agent_trading": {"risk_overrides": {"max_position_fraction": 0.05, "max_daily_loss_fraction": 0.02},
                          "trades_log": str(tmp_path / "trades.jsonl"), "alerts": False, **agent},
    }


class FakeBroker:
    backend, market = "fake", "crypto"

    def __init__(self, equity=10_000.0, cash=10_000.0, positions=(), day_start=None, bid=100.0, ask=100.1,
                 age_s=1.0):
        self.snap = AccountSnapshot("fake", "USDT", equity, cash, cash, tuple(positions), day_start)
        self.bid, self.ask, self.age_s = bid, ask, age_s
        self.submitted, self.closed = [], 0

    def account(self):
        return self.snap

    def quote(self, symbol):
        return Quote(symbol, self.bid, self.ask, self.ask, int((NOW.timestamp() - self.age_s) * 1000), "fake")

    def submit(self, order, quote, risk):
        self.submitted.append(order)
        return {"status": "filled", "broker_order_id": f"b{len(self.submitted)}", "symbol": order.symbol}

    def close_all(self):
        self.closed += 1
        return {"status": "CLOSE_ALL_DONE", "results": []}


@pytest.fixture()
def store(tmp_path):
    s = DuckDBStore(tmp_path / "t.duckdb", "256MB", 1)
    yield s
    s.close()


def _signal(store, symbol="BTC/USDT", *, action="COMPRAR", validated=True, fraction=0.04, cvar=0.05,
            bar=NOW - timedelta(hours=12)):
    report = {"risk": {"cvar_99_1d_used": cvar}}
    store.execute(
        """INSERT INTO quant.signals (signal_id, symbol, asset_class, timeframe, bar_timestamp, action, direction,
           strategy, validated, suggested_fraction, report_json)
           VALUES (?, ?, 'crypto', '1d', ?, ?, 'x', 's', ?, ?, ?)""",
        [f"sig-{symbol}-{bar.isoformat()}", symbol, bar, action, validated, fraction, json.dumps(report)])


def _gate(tmp_path, store, broker=None, environ=None, provider=None, **agent):
    return Gate(_settings(tmp_path, **agent), store, broker or FakeBroker(), environ=environ or {},
                clock=lambda: NOW, jury_provider=provider)


# --- guard ---------------------------------------------------------------------------------
@pytest.mark.parametrize("env,settings_patch", [
    ({"LIVE_TRADING": "true"}, {}), ({"ALPACA_PAPER": "false"}, {}), ({"CRYPTO_TESTNET": "0"}, {}),
    ({"LIVE_TRADING": "quizás"}, {}), ({}, {"mode": "live"}), ({}, {"real_trading_enabled": True}),
])
def test_any_live_request_blocks_everything(tmp_path, store, env, settings_patch):
    settings = _settings(tmp_path)
    settings["trading"].update(settings_patch)
    assert live_requests(settings, env)
    with pytest.raises(ToolError):
        assert_paper_only(settings, env)
    _signal(store)
    gate = Gate(settings, store, FakeBroker(), environ=env, clock=lambda: NOW)
    ev = gate.evaluate("crypto", "BTC/USDT", "sell", qty=0.1)
    assert not ev.approved and ev.reasons == ["LIVE_BLOCKED"]


def test_paper_flags_explicitly_true_are_fine(tmp_path):
    assert live_requests(_settings(tmp_path), {"LIVE_TRADING": "false", "ALPACA_PAPER": "true",
                                               "CRYPTO_TESTNET": "true"}) == []


# --- límites ---------------------------------------------------------------------------------
def test_overrides_can_only_tighten(tmp_path):
    limits = effective_limits(_settings(tmp_path)["risk"] and _settings(tmp_path),
                              {"max_position_fraction": 0.5, "max_daily_loss_fraction": 0.01})
    assert limits.max_position_fraction == 0.10  # 0.5 relajaría: se ignora
    assert limits.max_daily_loss_fraction == 0.01
    assert limits.allow_short is False


def test_yaml_off_is_parsed_as_off(tmp_path):
    assert AgentConfig.from_settings(_settings(tmp_path, order_jury=False)).jury == "off"


# --- evaluación ------------------------------------------------------------------------------
def test_buy_with_validated_signal_is_approved(tmp_path, store):
    _signal(store)
    ev = _gate(tmp_path, store).evaluate("crypto", "btc-usdt", "buy", notional=300)
    assert ev.approved, ev.reasons
    out = ev.compact()
    assert out["approved"] is True and out["reason"] == "OK" and out["symbol"] == "BTC/USDT"
    assert out["limits"]["max_position_fraction"] == 0.05


@pytest.mark.parametrize("kwargs,reason", [
    ({}, "NO_SIGNAL"),
    ({"validated": False}, "SIGNAL_NOT_VALIDATED"),
    ({"action": "VENDER"}, "SIGNAL_NOT_BUY"),
    ({"bar": NOW - timedelta(days=5)}, "SIGNAL_STALE"),
    ({"fraction": 0.0}, "SIGNAL_ZERO_SIZE"),
])
def test_buy_requires_recent_validated_signal(tmp_path, store, kwargs, reason):
    if kwargs:
        _signal(store, **kwargs)
    ev = _gate(tmp_path, store).evaluate("crypto", "BTC/USDT", "buy", notional=100)
    assert not ev.approved and reason in ev.reasons


def test_position_capped_by_5pct_and_signal_size(tmp_path, store):
    _signal(store, fraction=0.10, cvar=0.01)
    ev = _gate(tmp_path, store).evaluate("crypto", "BTC/USDT", "buy", notional=600)  # 6 % > 5 %
    assert "MAX_POSITION_FRACTION_EXCEEDED" in ev.reasons
    _signal(store, fraction=0.02, cvar=0.01, bar=NOW - timedelta(hours=1))
    ev = _gate(tmp_path, store).evaluate("crypto", "BTC/USDT", "buy", notional=300)  # 3 % > 2 % sugerido
    assert ev.reasons == ["ABOVE_SIGNAL_SUGGESTED_SIZE"]


def test_cvar_from_signal_is_enforced(tmp_path, store):
    _signal(store, fraction=0.05, cvar=0.20)  # 400 * 0.20 = 80 > 0.5 % de 10.000
    ev = _gate(tmp_path, store).evaluate("crypto", "BTC/USDT", "buy", notional=400)
    assert "MAX_POSITION_CVAR_EXCEEDED" in ev.reasons


def test_daily_loss_halts_buys_but_allows_sells(tmp_path, store):
    _signal(store)
    pos = Position("BTC/USDT", 1.0, 100.0)
    broker = FakeBroker(equity=9_700.0, cash=9_600.0, positions=[pos], day_start=10_000.0)
    gate = _gate(tmp_path, store, broker)
    ev = gate.evaluate("crypto", "BTC/USDT", "buy", notional=100)
    assert not ev.approved and ev.decision == "HALT" and "DAILY_LOSS_LIMIT_REACHED" in ev.reasons
    assert gate.evaluate("crypto", "BTC/USDT", "sell", qty=0.5).approved


def test_day_start_equity_is_recorded_once_per_day(tmp_path, store):
    _signal(store)
    gate = _gate(tmp_path, store, FakeBroker(equity=10_000.0))
    gate.evaluate("crypto", "BTC/USDT", "buy", notional=100)
    gate.broker = FakeBroker(equity=9_750.0, cash=9_750.0)
    ev = gate.evaluate("crypto", "BTC/USDT", "buy", notional=100)
    assert ev.context["day_start_equity"] == 10_000.0 and "DAILY_LOSS_LIMIT_REACHED" in ev.reasons


@pytest.mark.parametrize("broker,reason", [
    (FakeBroker(age_s=120), "STALE_MARKET_DATA"),
    (FakeBroker(bid=100, ask=102), "SPREAD_TOO_WIDE"),
    (FakeBroker(bid=None, ask=None), "NO_PRICE"),
    (FakeBroker(equity=None), "EQUITY_UNKNOWN"),
])
def test_market_data_and_account_checks(tmp_path, store, broker, reason):
    _signal(store)
    if reason == "NO_PRICE":
        broker.quote = lambda s: Quote(s, None, None, None, None, "fake")
    ev = _gate(tmp_path, store, broker).evaluate("crypto", "BTC/USDT", "buy", notional=100)
    assert not ev.approved and reason in ev.reasons


def test_missing_bid_ask_is_treated_as_too_wide(tmp_path, store):
    _signal(store)
    broker = FakeBroker()
    broker.quote = lambda s: Quote(s, None, None, 100.0, int(NOW.timestamp() * 1000), "fake")
    ev = _gate(tmp_path, store, broker).evaluate("crypto", "BTC/USDT", "buy", notional=100)
    assert "SPREAD_TOO_WIDE" in ev.reasons


@pytest.mark.parametrize("kwargs,reason", [
    ({"qty": 1, "notional": 1}, "GIVE_QTY_OR_NOTIONAL"), ({}, "GIVE_QTY_OR_NOTIONAL"),
    ({"qty": 1, "order_type": "limit"}, "INVALID_ORDER_TYPE"),
    ({"qty": 1, "order_type": "stop"}, "INVALID_ORDER_TYPE"),
    ({"qty": 1, "order_type": "limit", "limit_price": -1.0}, "NON_POSITIVE_OR_NON_FINITE_PRICE"),
])
def test_input_validation(tmp_path, store, kwargs, reason):
    assert _gate(tmp_path, store).evaluate("crypto", "BTC/USDT", "buy", **kwargs).reasons == [reason]


def test_halt_blocks_buys_not_sells(tmp_path, store):
    _signal(store)
    gate = _gate(tmp_path, store, FakeBroker(positions=[Position("BTC/USDT", 1.0, 100.0)]))
    set_halt(gate.cfg, "prueba")
    assert gate.evaluate("crypto", "BTC/USDT", "buy", notional=100).reasons == ["AGENT_HALTED"]
    assert gate.evaluate("crypto", "BTC/USDT", "sell", qty=1).approved


# --- jurado ----------------------------------------------------------------------------------
class Jury:
    def __init__(self, approved=True, boom=False):
        self.approved, self.boom, self.calls = approved, boom, 0

    def verdict(self, request):
        self.calls += 1
        if self.boom:
            raise RuntimeError("caído")
        assert request["symbol"] == "BTC/USDT" and "context" in request
        return {"approved": self.approved, "reason": "test", "confidence": 0.7}


@pytest.mark.parametrize("mode,provider,approved,reason", [
    ("required", None, False, "JURY_UNAVAILABLE"),
    ("required", Jury(False), False, "JURY_VETO"),
    ("required", Jury(boom=True), False, "JURY_ERROR"),
    ("required", Jury(True), True, None),
    ("advisory", Jury(False), True, None),
    ("advisory", None, True, None),
])
def test_jury_hook_can_only_veto(tmp_path, store, mode, provider, approved, reason, monkeypatch):
    monkeypatch.setattr(jury, "load_provider", lambda: None)
    _signal(store)
    ev = _gate(tmp_path, store, provider=provider, order_jury=mode).evaluate("crypto", "BTC/USDT", "buy", notional=100)
    assert ev.approved is approved
    if reason:
        assert ev.reasons == [reason]


def test_jury_not_consulted_when_risk_rejects_or_on_sells(tmp_path, store):
    j = Jury(True)
    gate = _gate(tmp_path, store, FakeBroker(positions=[Position("BTC/USDT", 1.0, 100.0)]), provider=j,
                 order_jury="required")
    assert not gate.evaluate("crypto", "BTC/USDT", "buy", notional=100).approved  # sin señal
    assert gate.evaluate("crypto", "BTC/USDT", "sell", qty=1).approved
    assert j.calls == 0


# --- ejecución, idempotencia y bitácora ---------------------------------------------------------
def test_place_submits_once_and_logs(tmp_path, store):
    _signal(store)
    broker = FakeBroker()
    gate = _gate(tmp_path, store, broker)
    first = gate.place("crypto", "BTC/USDT", "buy", notional=200, justification="cruce validado")
    assert first["ok"] and len(broker.submitted) == 1
    second = gate.place("crypto", "BTC/USDT", "buy", notional=200, justification="otra vez")
    assert second["reason"] == "DUPLICATE_ORDER" and len(broker.submitted) == 1
    row = store.fetchone("SELECT status, broker_order_id, justification FROM trading.agent_orders")
    assert row == ("filled", "b1", "cruce validado")
    records = audit.tail(gate.cfg.trades_log, 10)
    assert [r["event"] for r in records] == ["order_submitted", "order_rejected"]
    assert audit.verify(gate.cfg.trades_log)["ok"]


def test_rejected_order_never_reaches_broker(tmp_path, store):
    broker = FakeBroker()
    out = _gate(tmp_path, store, broker).place("crypto", "BTC/USDT", "buy", notional=100)
    assert out["ok"] is False and out["reason"] == "NO_SIGNAL" and broker.submitted == []


def test_network_failure_reserves_id_against_retries(tmp_path, store):
    _signal(store)
    broker = FakeBroker()

    def boom(*a):
        raise ToolError("NETWORK", "timeout")
    broker.submit = boom
    gate = _gate(tmp_path, store, broker)
    with pytest.raises(ToolError):
        gate.place("crypto", "BTC/USDT", "buy", notional=100)
    assert store.fetchone("SELECT status FROM trading.agent_orders")[0] == "UNKNOWN"
    assert gate.place("crypto", "BTC/USDT", "buy", notional=100)["reason"] == "DUPLICATE_ORDER"


def test_client_order_id_is_short_and_stable(tmp_path):
    from financia2.ops.brokers.base import OrderRequest

    order = OrderRequest("crypto", "BTC/USDT", "buy", 0.01)
    a, b = client_order_id(order, 60, 1_000_020.0), client_order_id(order, 60, 1_000_070.0)
    assert a == b and len(a) <= 36 and client_order_id(order, 60, 1_000_090.0) != a


def test_close_all_halts_and_logs(tmp_path, store):
    broker = FakeBroker()
    gate = _gate(tmp_path, store, broker)
    out = gate.close_all("prueba")
    assert out["ok"] and broker.closed == 1 and gate.cfg.halt_file.exists()
    assert audit.tail(gate.cfg.trades_log, 1)[0]["event"] == "close_all"


# --- broker local --------------------------------------------------------------------------------
def test_local_broker_round_trip(tmp_path, store):
    _signal(store)
    prices = {"BTC/USDT": 100.0}

    def quote_fn(symbol):
        p = prices[symbol]
        return Quote(symbol, p, p * 1.0001, p, int(NOW.timestamp() * 1000), "test")
    settings = _settings(tmp_path)
    limits = effective_limits(settings, settings["agent_trading"]["risk_overrides"])
    broker = LocalPaperBroker("crypto", store, RiskEngine(limits), quote_fn, initial_balances={"USDT": 10_000.0})
    gate = Gate(settings, store, broker, environ={}, clock=lambda: NOW)
    out = gate.place("crypto", "BTC/USDT", "buy", notional=300)
    assert out["ok"], out
    snap = broker.account()
    assert snap.position("BTC/USDT").qty == pytest.approx(300 / 100.01, rel=1e-6)
    assert snap.equity == pytest.approx(10_000, rel=2e-3)
    with pytest.raises(ToolError):
        broker.submit(out and gate.evaluate("crypto", "BTC/USDT", "sell", qty=1).order.__class__(
            "crypto", "BTC/USDT", "sell", 1.0, "limit", 99.0), quote_fn("BTC/USDT"), {})
    closed = gate.close_all("fin")
    assert closed["results"][0]["status"] == "filled"
    assert broker.account().positions == ()


# --- auditoría, alertas, hilos ------------------------------------------------------------------
def test_audit_chain_detects_tampering(tmp_path):
    path = tmp_path / "t.jsonl"
    for i in range(3):
        audit.append(path, "note", {"i": i})
    assert audit.verify(path) == {"ok": True, "lines": 3, "first_bad_line": None}
    lines = path.read_text(encoding="utf-8").splitlines()
    lines[1] = lines[1].replace('"i":1', '"i":9')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert audit.verify(path)["first_bad_line"] == 2


def test_alert_disabled_without_tokens_and_never_raises():
    import httpx

    assert audit.alert("x", {}) == "disabled"
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(500)
    env = {"TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "42"}
    assert audit.alert("hola", env, transport=httpx.MockTransport(handler)) == "failed:500"
    assert sent and sent[0].url.host == "api.telegram.org"


def test_thread_limits(tmp_path):
    env: dict[str, str] = {}
    assert apply_thread_limits(None, env) == min(4, __import__("os").cpu_count() or 4)
    assert env["POLARS_MAX_THREADS"] == env["OMP_NUM_THREADS"]
    assert thread_count(None, {"FINANCIA2_THREADS": "1"}) == 1
    keep = {"POLARS_MAX_THREADS": "3"}
    apply_thread_limits(None, keep)
    assert keep["POLARS_MAX_THREADS"] == "3"


# --- CLI ------------------------------------------------------------------------------------------
def test_cli_risk_and_broker_commands(tmp_path, monkeypatch):
    from financia2.ops import cli_trading

    settings = _settings(tmp_path)
    settings["storage"].update(duckdb_path=str(tmp_path / "cli.duckdb"))
    monkeypatch.setattr(cli_trading, "_settings", lambda: settings)
    for var in ("LIVE_TRADING", "ALPACA_PAPER", "CRYPTO_TESTNET", "ALPACA_API_KEY", "CRYPTO_TESTNET_API_KEY",
                "TELEGRAM_BOT_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    runner = CliRunner()
    r = runner.invoke(cli_trading.risk_app, ["log-trade", "--json", '{"why":"test"}'])
    assert r.exit_code == 0 and json.loads(r.stdout)["ok"] is True
    r = runner.invoke(cli_trading.risk_app, ["journal", "--limit", "5", "--verificar"])
    assert json.loads(r.stdout)["integrity"]["ok"] is True
    r = runner.invoke(cli_trading.broker_app, ["close-all", "--market", "crypto"])
    assert r.exit_code == 1 and json.loads(r.stdout)["error"] == "CONFIRM_REQUIRED"
    r = runner.invoke(cli_trading.risk_app, ["limits"])
    out = json.loads(r.stdout)
    assert out["limits"]["max_position_fraction"] == 0.05 and out["backends"] == {"crypto": "local", "us": "local"}
    monkeypatch.setenv("LIVE_TRADING", "true")
    r = runner.invoke(cli_trading.risk_app, ["check", "--market", "crypto", "--symbol", "BTC/USDT",
                                             "--notional", "10"])
    assert r.exit_code == 2 and json.loads(r.stdout) | {} and json.loads(r.stdout)["reason"] == "LIVE_BLOCKED"
    assert len(r.stdout.strip().splitlines()) == 1


def test_signal_jury_veto_is_named(tmp_path, store):
    """El jurado de financia2.jury deja el tamaño en 0 al guardar la señal: el gate nombra su veredicto."""
    report = {"risk": {"cvar_99_1d_used": 0.05}, "jury": {"verdict": "VETO", "fraction_after_jury": 0.0}}
    bar = NOW - timedelta(hours=1)
    store.execute(
        """INSERT INTO quant.signals (signal_id, symbol, asset_class, timeframe, bar_timestamp, action, direction,
           strategy, validated, suggested_fraction, report_json)
           VALUES ('v1', 'BTC/USDT', 'crypto', '1d', ?, 'COMPRAR', 'x', 's', true, 0.0, ?)""",
        [bar, json.dumps(report)])
    ev = _gate(tmp_path, store).evaluate("crypto", "BTC/USDT", "buy", notional=100)
    assert ev.reasons[:2] == ["SIGNAL_ZERO_SIZE", "SIGNAL_JURY_VETO"]
    assert ev.compact()["signal"]["jury"] == "VETO"


@pytest.mark.parametrize("age_s,approved", [(-2.0, True), (-60.0, False), (29.0, True), (31.0, False)])
def test_quote_age_tolerates_small_clock_skew_only(tmp_path, store, age_s, approved):
    """Una cotización recibida después de empezar el control no es un dato inválido; una futura sí."""
    _signal(store)
    ev = _gate(tmp_path, store, FakeBroker(age_s=age_s)).evaluate("crypto", "BTC/USDT", "buy", notional=100)
    assert ev.approved is approved, ev.reasons
