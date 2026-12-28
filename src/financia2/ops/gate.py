"""Control pre-trade del agente: todo lo que separa una intención de una orden paper/testnet.

Orden de los controles (cualquiera rechaza; nada aquí lo decide un LLM):
1. Bloqueo de trading real (:mod:`financia2.ops.guard`).
2. Pausa de emergencia activa (tras ``broker close-all`` o ``risk pausar``): no se compra.
3. Capital, cotización, spread y frescura del dato del propio broker.
4. Compras: la última señal guardada del símbolo debe estar VALIDADA (walk-forward) y ser
   reciente; su tamaño sugerido y su CVaR acotan la posición.
5. Risk Engine determinista con los límites de ``settings.risk`` endurecidos por
   ``agent_trading.risk_overrides`` (solo pueden endurecer: se aplica el mínimo).
6. Jurado opcional (solo puede vetar compras).
7. Idempotencia: la misma orden en la misma ventana se rechaza como duplicada.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from financia2.ops import audit, jury
from financia2.ops.brokers.base import AccountSnapshot, Broker, OrderRequest, Quote, normalize_symbol, risk_symbol
from financia2.ops.guard import live_requests
from financia2.ops.output import ToolError, round_sig
from financia2.risk.engine import Decision, OrderIntent, RiskContext, RiskEngine, RiskLimits
from financia2.storage.duckdb_store import DuckDBStore

MAX_CLOCK_SKEW_SECONDS = 5.0
BUY_ACTIONS = {"COMPRAR", "MANTENER"}
_FRACTION_KEYS = ("max_position_fraction", "max_portfolio_exposure_fraction", "max_daily_loss_fraction",
                  "max_position_cvar_fraction")
_TIGHTEN_MIN_KEYS = _FRACTION_KEYS + ("max_order_notional", "max_spread_bps", "max_market_data_age_seconds")

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS trading.agent_orders (
        client_order_id VARCHAR PRIMARY KEY, market VARCHAR NOT NULL, backend VARCHAR NOT NULL,
        symbol VARCHAR NOT NULL, side VARCHAR NOT NULL, qty DOUBLE NOT NULL, order_type VARCHAR NOT NULL,
        limit_price DOUBLE, reference_price DOUBLE, notional DOUBLE, status VARCHAR NOT NULL,
        broker_order_id VARCHAR, justification VARCHAR, risk_json JSON, response_json JSON,
        created_at TIMESTAMPTZ DEFAULT current_timestamp)""",
    """CREATE TABLE IF NOT EXISTS risk.agent_equity_days (
        market VARCHAR NOT NULL, backend VARCHAR NOT NULL, day DATE NOT NULL, start_equity DOUBLE NOT NULL,
        recorded_at TIMESTAMPTZ DEFAULT current_timestamp, PRIMARY KEY(market, backend, day))""",
]


def ensure_schema(store: DuckDBStore) -> None:
    """Migración aditiva 0003 (solo CREATE IF NOT EXISTS: no toca datos existentes)."""
    with store.transaction() as conn:
        for statement in SCHEMA:
            conn.execute(statement)
        conn.execute("INSERT OR IGNORE INTO meta.schema_migrations(version) VALUES ('0003_agent_tools')")


@dataclass(frozen=True)
class AgentConfig:
    backends: dict[str, str]
    initial_balances: dict[str, dict[str, float]]
    risk_overrides: dict[str, Any]
    max_signal_age_hours: dict[str, float]
    jury: str
    trades_log: Path
    halt_file: Path
    alerts: bool
    idempotency_window_seconds: int

    @classmethod
    def from_settings(cls, settings: Mapping[str, Any]) -> AgentConfig:
        from financia2.config import PROJECT_ROOT

        raw = settings.get("agent_trading", {}) or {}

        def path(value: str | None, default: str) -> Path:
            p = Path(value or default)
            return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()

        runtime = Path(settings.get("storage", {}).get("runtime_root", PROJECT_ROOT / "data" / "runtime"))
        return cls(
            backends={"crypto": "auto", "us": "auto", **(raw.get("backends") or {})},
            initial_balances={"crypto": {"USDT": 10_000.0}, "us": {"USD": 10_000.0},
                              **(raw.get("initial_balances") or {})},
            risk_overrides=dict(raw.get("risk_overrides") or {}),
            max_signal_age_hours={"crypto": 48.0, "us": 96.0, **(raw.get("max_signal_age_hours") or {})},
            # YAML 1.1 lee `off` sin comillas como False: se acepta como "off".
            jury="off" if raw.get("order_jury") in (None, False) else str(raw.get("order_jury")),
            trades_log=path(raw.get("trades_log"), "logs/trades.jsonl"),
            halt_file=runtime / "agent_halt.json",
            alerts=bool(raw.get("alerts", True)),
            idempotency_window_seconds=int(raw.get("idempotency_window_seconds", 60)),
        )


def effective_limits(settings: Mapping[str, Any], overrides: Mapping[str, Any]) -> RiskLimits:
    """Límites del agente: ``settings.risk`` endurecido por ``overrides`` (nunca relajado)."""
    base = RiskLimits.from_settings(settings.get("risk"))
    tighter = RiskLimits.from_settings({k: v for k, v in overrides.items() if k in _TIGHTEN_MIN_KEYS})
    values = {k: min(getattr(base, k), getattr(tighter, k)) if k in overrides else getattr(base, k)
              for k in _TIGHTEN_MIN_KEYS}
    return replace(base, **values, allow_short=False)


# --- pausa de emergencia ------------------------------------------------------------------
def halt_status(cfg: AgentConfig) -> dict[str, Any] | None:
    if not cfg.halt_file.exists():
        return None
    try:
        return json.loads(cfg.halt_file.read_text(encoding="utf-8"))
    except ValueError:
        return {"reason": "archivo de pausa ilegible (se trata como pausa activa)"}


def set_halt(cfg: AgentConfig, reason: str) -> dict[str, Any]:
    data = {"since": datetime.now(UTC).isoformat(timespec="seconds"), "reason": reason[:200]}
    cfg.halt_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg.halt_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(cfg.halt_file)
    return data


def clear_halt(cfg: AgentConfig) -> bool:
    if cfg.halt_file.exists():
        cfg.halt_file.unlink()
        return True
    return False


# --- señal validada ------------------------------------------------------------------------
def latest_signal(store: DuckDBStore, symbol: str) -> dict[str, Any] | None:
    row = store.fetchone(
        """SELECT action, validated, bar_timestamp, timeframe, suggested_fraction, report_json, strategy
           FROM quant.signals WHERE symbol=? ORDER BY bar_timestamp DESC, created_at DESC LIMIT 1""", [symbol])
    if row is None:
        return None
    action, validated, bar_ts, timeframe, fraction, report_json, strategy = row
    report = json.loads(report_json) if isinstance(report_json, str) else (report_json or {})
    cvar = (report.get("risk") or {}).get("cvar_99_1d_used")
    verdict = (report.get("jury") or {}).get("verdict")
    if isinstance(bar_ts, datetime) and bar_ts.tzinfo is None:
        bar_ts = bar_ts.replace(tzinfo=UTC)
    return {"action": action, "validated": bool(validated), "bar_ts": bar_ts, "tf": timeframe,
            "fraction": float(fraction or 0.0), "cvar": cvar, "strategy": strategy, "jury": verdict}


def _signal_check(signal: dict[str, Any] | None, max_age_hours: float, now: datetime) -> list[str]:
    if signal is None:
        return ["NO_SIGNAL"]
    reasons = []
    if not signal["validated"]:
        reasons.append("SIGNAL_NOT_VALIDATED")
    if signal["action"] not in BUY_ACTIONS:
        reasons.append("SIGNAL_NOT_BUY")
    bar_ts = signal["bar_ts"]
    if not isinstance(bar_ts, datetime) or now - bar_ts > timedelta(hours=max_age_hours):
        reasons.append("SIGNAL_STALE")
    if signal["fraction"] <= 0:
        reasons.append("SIGNAL_ZERO_SIZE")
        # El jurado de la señal (financia2.jury) dejó el tamaño en 0: se nombra su veredicto.
        if signal.get("jury") in ("VETO", "RECHAZA", "SIN_QUORUM"):
            reasons.append(f"SIGNAL_JURY_{signal['jury']}")
    return reasons


# --- capital al inicio del día -------------------------------------------------------------
def day_start_equity(store: DuckDBStore, market: str, snapshot: AccountSnapshot, now: datetime) -> float:
    if snapshot.day_start_equity and snapshot.day_start_equity > 0:
        return float(snapshot.day_start_equity)
    day = now.astimezone(UTC).date()
    store.execute("""INSERT INTO risk.agent_equity_days(market, backend, day, start_equity) VALUES (?, ?, ?, ?)
                     ON CONFLICT DO NOTHING""", [market, snapshot.backend, day, float(snapshot.equity or 0.0)])
    row = store.fetchone("SELECT start_equity FROM risk.agent_equity_days WHERE market=? AND backend=? AND day=?",
                         [market, snapshot.backend, day])
    return float(row[0])


def client_order_id(order: OrderRequest, window_seconds: int, now: float | None = None) -> str:
    bucket = int((now if now is not None else time.time()) // max(1, window_seconds))
    key = f"{order.market}|{order.symbol}|{order.side}|{order.qty:.10g}|{order.order_type}|{order.limit_price}|{bucket}"
    return "f2-" + hashlib.sha256(key.encode()).hexdigest()[:24]


@dataclass
class Evaluation:
    approved: bool
    decision: str
    reasons: list[str]
    order: OrderRequest | None
    quote: Quote | None
    notional: float | None
    context: dict[str, Any]
    signal: dict[str, Any] | None
    jury: dict[str, Any] | None
    limits: dict[str, Any]

    def compact(self) -> dict[str, Any]:
        out: dict[str, Any] = {"approved": self.approved, "decision": self.decision,
                               "reason": ",".join(self.reasons) if self.reasons else "OK"}
        if self.order:
            out.update(symbol=self.order.symbol, side=self.order.side, qty=round_sig(self.order.qty, 8))
        if self.notional is not None:
            out["notional"] = round_sig(self.notional, 6)
        ctx = self.context
        if ctx:
            out["ctx"] = {k: round_sig(v, 6) if isinstance(v, float) else v for k, v in ctx.items()
                          if k in ("equity", "cash", "daily_pnl", "position_value", "spread_bps", "data_age_s",
                                   "cvar_99_1d")}
        if self.signal:
            out["signal"] = {"action": self.signal["action"], "validated": self.signal["validated"],
                             "fraction": self.signal["fraction"], "tf": self.signal["tf"],
                             **({"jury": self.signal["jury"]} if self.signal.get("jury") else {})}
        if self.jury and self.jury.get("mode") != "off":
            out["jury"] = self.jury
        out["limits"] = {k: self.limits[k] for k in ("max_position_fraction", "max_daily_loss_fraction")}
        return out


class Gate:
    def __init__(self, settings: Mapping[str, Any], store: DuckDBStore, broker: Broker, *,
                 environ: Mapping[str, str] | None = None, clock: Callable[[], datetime] | None = None,
                 jury_provider: jury.JuryProvider | None = None):
        self.settings, self.store, self.broker = settings, store, broker
        self.environ = os.environ if environ is None else environ
        self.cfg = AgentConfig.from_settings(settings)
        self.limits = effective_limits(settings, self.cfg.risk_overrides)
        self.engine = RiskEngine(self.limits)
        self.clock = clock or (lambda: datetime.now(UTC))
        self.jury_provider = jury_provider
        ensure_schema(store)

    def _reject(self, reasons: list[str], order: OrderRequest | None = None, **kw: Any) -> Evaluation:
        decision = "HALT" if any(r in ("DAILY_LOSS_LIMIT_REACHED", "AGENT_HALTED") for r in reasons) else "REJECT"
        return Evaluation(False, decision, reasons, order, kw.get("quote"), kw.get("notional"),
                          kw.get("context", {}), kw.get("signal"), kw.get("jury"), asdict(self.limits))

    def evaluate(self, market: str, symbol: str, side: str, *, qty: float | None = None,
                 notional: float | None = None, order_type: str = "market", limit_price: float | None = None,
                 justification: str = "") -> Evaluation:
        now = self.clock()
        try:
            symbol = normalize_symbol(market, symbol)
        except ValueError:
            return self._reject(["INVALID_SYMBOL"])
        if side not in ("buy", "sell"):
            return self._reject(["INVALID_SIDE"])
        if order_type not in ("market", "limit") or (order_type == "limit") != (limit_price is not None):
            return self._reject(["INVALID_ORDER_TYPE"])
        if limit_price is not None and not (math.isfinite(limit_price) and limit_price > 0):
            return self._reject(["NON_POSITIVE_OR_NON_FINITE_PRICE"])
        if (qty is None) == (notional is None):
            return self._reject(["GIVE_QTY_OR_NOTIONAL"])
        live = live_requests(self.settings, self.environ)
        if live:
            return self._reject(["LIVE_BLOCKED"], context={"causes": live})
        if side == "buy" and halt_status(self.cfg) is not None:
            return self._reject(["AGENT_HALTED"])

        snapshot = self.broker.account()
        quote = self.broker.quote(symbol)
        ref = limit_price if order_type == "limit" else quote.reference_price(side)
        if not ref:
            return self._reject(["NO_PRICE"], quote=quote)
        if qty is None:
            qty = float(notional) / ref
        order = OrderRequest(market, symbol, side, float(qty), order_type, limit_price, "", justification[:500])
        order = replace(order, client_order_id=client_order_id(order, self.cfg.idempotency_window_seconds,
                                                               now.timestamp()))
        order_notional = order.qty * ref
        if snapshot.equity is None or not math.isfinite(snapshot.equity) or snapshot.equity <= 0:
            return self._reject(["EQUITY_UNKNOWN"], order, quote=quote, notional=order_notional)
        start = day_start_equity(self.store, market, snapshot, now)
        position = snapshot.position(symbol)
        position_value = abs(position.market_value or 0.0) if position else 0.0
        gross = sum(abs(p.market_value or 0.0) for p in snapshot.positions)
        spread = quote.spread_bps()
        # La edad se mide al recibir la cotización, no al empezar: pedir la cuenta y el precio tarda, y una
        # cotización más nueva que ``now`` daba edad negativa y rechazo. Se tolera un pequeño desfase de
        # reloj con el exchange; una fecha claramente futura sigue siendo negativa y se rechaza.
        age = (self.clock().timestamp() * 1000 - quote.timestamp_ms) / 1000 if quote.timestamp_ms else math.inf
        if -MAX_CLOCK_SKEW_SECONDS <= age < 0:
            age = 0.0
        context = {"equity": float(snapshot.equity), "cash": float(snapshot.cash), "day_start_equity": start,
                   "daily_pnl": float(snapshot.equity) - start, "position_value": position_value,
                   "spread_bps": spread, "data_age_s": None if math.isinf(age) else round(max(age, 0.0), 1),
                   "backend": snapshot.backend}

        reasons: list[str] = []
        signal = None
        cvar = None
        if side == "buy":
            signal = latest_signal(self.store, symbol)
            reasons += _signal_check(signal, self.cfg.max_signal_age_hours.get(market, 48.0), now)
            if signal and not reasons:
                cvar = signal["cvar"]
                if position_value + order_notional > signal["fraction"] * snapshot.equity + 1e-9:
                    reasons.append("ABOVE_SIGNAL_SUGGESTED_SIZE")
        context["cvar_99_1d"] = cvar
        decision = self.engine.evaluate(
            OrderIntent(risk_symbol(market, symbol, snapshot.currency), side, order.qty, ref),
            RiskContext(equity=float(snapshot.equity), cash=float(snapshot.cash),
                        current_position_value=position_value, gross_exposure=gross,
                        daily_pnl=context["daily_pnl"],
                        # Sin bid/ask no se puede medir el spread: se trata como demasiado ancho (fail closed).
                        spread_bps=spread if spread is not None else self.limits.max_spread_bps + 1,
                        market_data_age_seconds=age if math.isfinite(age) else 1e9,
                        base_balance=max(position.qty, 0.0) if position else 0.0, cvar_99_1d=cvar))
        reasons += [r for r in decision.reasons if r not in reasons]
        risk_ctx = {"equity": float(snapshot.equity), "gross_exposure": gross, "current_position_value": position_value,
                    "spread_bps": spread or 0.0, "market_data_age_seconds": age if math.isfinite(age) else 1e9,
                    "cvar_99_1d": cvar}
        context["_risk"] = risk_ctx
        if reasons:
            ev = self._reject(reasons, order, quote=quote, notional=order_notional, context=context, signal=signal)
            if decision.decision == Decision.HALT:
                ev.decision = "HALT"
            return ev

        verdict_reason, jury_record = (None, {"mode": "off"})
        if side == "buy":  # vender (reducir riesgo) nunca depende del jurado
            verdict_reason, jury_record = jury.consult(self.cfg.jury, {
                "market": market, "symbol": symbol, "side": side, "qty": order.qty, "notional": order_notional,
                "justification": order.justification, "signal": {k: v for k, v in (signal or {}).items()
                                                                 if k != "bar_ts"},
                "context": {k: v for k, v in context.items() if k != "_risk"}}, self.jury_provider)
        if verdict_reason:
            return self._reject([verdict_reason], order, quote=quote, notional=order_notional, context=context,
                                signal=signal, jury=jury_record)
        return Evaluation(True, "APPROVE", [], order, quote, order_notional, context, signal, jury_record,
                          asdict(self.limits))

    # --- ejecución -------------------------------------------------------------------------
    def _log(self, event: str, payload: dict[str, Any]) -> None:
        audit.append(self.cfg.trades_log, event, payload)

    def _alert(self, text: str) -> str:
        return audit.alert(text, self.environ) if self.cfg.alerts else "disabled"

    def place(self, market: str, symbol: str, side: str, **kwargs: Any) -> dict[str, Any]:
        ev = self.evaluate(market, symbol, side, **kwargs)
        base = {"market": market, "backend": getattr(self.broker, "backend", "?"), "justification":
                kwargs.get("justification", "")[:500], "check": ev.compact()}
        if not ev.approved:
            self._log("order_rejected", base)
            return {"ok": False, "status": "REJECTED", **ev.compact()}
        order = ev.order
        assert order is not None and ev.quote is not None
        existing = self.store.fetchone("SELECT status FROM trading.agent_orders WHERE client_order_id=?",
                                       [order.client_order_id])
        if existing:
            self._log("order_rejected", {**base, "reason": "DUPLICATE_ORDER"})
            return {"ok": False, "status": "REJECTED", "approved": False, "reason": "DUPLICATE_ORDER",
                    "client_order_id": order.client_order_id}
        # Se reserva el id ANTES de enviar: si la red falla a mitad, un reintento no duplica la orden.
        self.store.execute(
            """INSERT INTO trading.agent_orders (client_order_id, market, backend, symbol, side, qty, order_type,
               limit_price, reference_price, notional, status, justification, risk_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)""",
            [order.client_order_id, market, base["backend"], order.symbol, order.side, order.qty, order.order_type,
             order.limit_price, ev.quote.reference_price(order.side), ev.notional, order.justification,
             json.dumps(ev.compact(), default=str)])
        try:
            result = self.broker.submit(order, ev.quote, {"context": ev.context["_risk"], "decision": ev.compact()})
        except ToolError as exc:
            status = "UNKNOWN" if exc.code == "NETWORK" else "FAILED"
            self.store.execute("UPDATE trading.agent_orders SET status=?, response_json=? WHERE client_order_id=?",
                               [status, json.dumps(exc.payload(), default=str), order.client_order_id])
            self._log("order_failed", {**base, "client_order_id": order.client_order_id, "error": exc.payload()})
            raise
        self.store.execute(
            "UPDATE trading.agent_orders SET status=?, broker_order_id=?, response_json=? WHERE client_order_id=?",
            [str(result.get("status", "submitted")), str(result.get("broker_order_id") or ""),
             json.dumps(result, default=str), order.client_order_id])
        self._log("order_submitted", {**base, "client_order_id": order.client_order_id, "result": result})
        alert = self._alert(f"{order.side.upper()} {order.qty:.6g} {order.symbol} ({market}, "
                            f"{base['backend']}) ≈ {ev.notional:.2f} → {result.get('status')}")
        return {"ok": True, "status": result.get("status"), "order": result, "check": ev.compact(), "alert": alert}

    def close_all(self, reason: str) -> dict[str, Any]:
        halt = set_halt(self.cfg, reason or "close-all")
        result = self.broker.close_all()
        self._log("close_all", {"market": getattr(self.broker, "market", "?"),
                                "backend": getattr(self.broker, "backend", "?"), "reason": reason, "result": result})
        alert = self._alert(f"CIERRE DE EMERGENCIA ({getattr(self.broker, 'market', '?')}): {reason}")
        return {"ok": True, "halt": halt, **result, "alert": alert}
