"""``financia2 broker ...`` y ``financia2 risk ...``: ejecución paper/testnet y control de riesgo.

Una línea de JSON minificado por comando. ``broker order`` pasa SIEMPRE por el mismo control que
``risk check`` (no es un paso que el agente pueda saltarse) y registra todo en ``logs/trades.jsonl``.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from contextlib import closing
from typing import Any

import typer

from financia2.ops.output import ToolError, emit

broker_app = typer.Typer(help="Broker paper/testnet (nunca real): estado, órdenes y cierre de emergencia.",
                         no_args_is_help=True, add_completion=False)
risk_app = typer.Typer(help="Control de riesgo determinista: verificar, bitácora y pausa de emergencia.",
                       no_args_is_help=True, add_completion=False)

MARKET_OPT = typer.Option(..., "--market", help="crypto | us")
MAX_POSITIONS_SHOWN = 20


def _run(build: Callable[[], Any]) -> None:
    try:
        payload = build()
    except ToolError as err:
        emit(err.payload())
        raise typer.Exit(1) from None
    except ValueError as err:
        emit(ToolError("BAD_INPUT", str(err)[:200]).payload())
        raise typer.Exit(1) from None
    emit(payload)
    if isinstance(payload, dict) and (payload.get("ok") is False or payload.get("approved") is False):
        raise typer.Exit(2)  # rechazo de riesgo: código distinto de un error técnico


def _settings() -> dict[str, Any]:
    from financia2.config import load_settings

    return load_settings()


def _gate(market: str):
    from financia2.ops.factory import build_broker, open_store
    from financia2.ops.gate import Gate

    settings = _settings()
    store = open_store(settings)
    try:
        gate = Gate(settings, store, build_broker(market, settings, store))
    except Exception:
        store.close()
        raise
    return gate


def _check_market(market: str) -> str:
    market = market.strip().lower()
    if market not in ("crypto", "us"):
        raise ToolError("BAD_MARKET", "Mercado: crypto | us")
    return market


# --- broker ----------------------------------------------------------------------------------
@broker_app.command("status")
def status(
    market: str = MARKET_OPT,
    limit: int = typer.Option(MAX_POSITIONS_SHOWN, "--limit", min=1, max=100, help="Posiciones a mostrar"),
) -> None:
    """Capital, poder de compra y posiciones abiertas."""
    def build() -> dict[str, Any]:
        from financia2.ops.gate import halt_status

        gate = _gate(_check_market(market))
        with closing(gate.store):
            snap = gate.broker.account()
            positions = sorted(snap.positions, key=lambda p: -(abs(p.market_value or 0.0)))
            from financia2.ops.output import round_sig

            out: dict[str, Any] = {
                "ok": True, "market": market, "backend": snap.backend, "ccy": snap.currency,
                "equity": round_sig(snap.equity, 8), "cash": round_sig(snap.cash, 8),
                "buying_power": round_sig(snap.buying_power, 8),
                "positions": [[p.symbol, round_sig(p.qty, 8), round_sig(p.market_value, 6)] for p in positions[:limit]],
                "n_positions": len(positions), "paper": True}
            if snap.equity:
                from datetime import UTC, datetime

                from financia2.ops.gate import day_start_equity

                start = day_start_equity(gate.store, market, snap, datetime.now(UTC))
                out["daily_pnl"] = round_sig(snap.equity - start, 6)
            if snap.warnings:
                out["warnings"] = list(snap.warnings)[:3]
            halt = halt_status(gate.cfg)
            if halt:
                out["halt"] = halt
            return out
    _run(build)


@broker_app.command("order")
def order(
    market: str = MARKET_OPT,
    symbol: str = typer.Option(..., "--symbol", help="BTC/USDT (crypto) o SPY (us)"),
    side: str = typer.Option(..., "--side", help="buy | sell"),
    qty: float = typer.Option(None, "--qty", help="Cantidad (o usa --notional)"),
    notional: float = typer.Option(None, "--notional", help="Importe en la moneda de la cuenta (alternativa a --qty)"),
    order_type: str = typer.Option("market", "--type", help="market | limit"),
    price: float = typer.Option(None, "--price", help="Precio límite (solo --type limit)"),
    reason: str = typer.Option(..., "--reason", help="Justificación breve (queda en la bitácora)"),
) -> None:
    """Envía una orden a paper/testnet tras pasar el control de riesgo completo."""
    def build() -> dict[str, Any]:
        gate = _gate(_check_market(market))
        with closing(gate.store):
            return gate.place(market, symbol, side.strip().lower(), qty=qty, notional=notional,
                              order_type=order_type.strip().lower(), limit_price=price, justification=reason)
    _run(build)


@broker_app.command("close-all")
def close_all(market: str = MARKET_OPT,
              confirmar: bool = typer.Option(False, "--confirmar", help="Obligatorio: confirma el cierre total"),
              reason: str = typer.Option("cierre de emergencia", "--reason")) -> None:
    """Interruptor de emergencia: cancela órdenes, cierra posiciones y pausa las compras del agente."""
    def build() -> dict[str, Any]:
        if not confirmar:
            raise ToolError("CONFIRM_REQUIRED", "Añade --confirmar para cerrar todas las posiciones")
        gate = _gate(_check_market(market))
        with closing(gate.store):
            return gate.close_all(reason)
    _run(build)


# --- risk ------------------------------------------------------------------------------------
@risk_app.command("check")
def check(
    market: str = MARKET_OPT,
    symbol: str = typer.Option(..., "--symbol"),
    notional: float = typer.Option(None, "--notional", help="Importe a operar"),
    qty: float = typer.Option(None, "--qty", help="Cantidad (alternativa a --notional)"),
    side: str = typer.Option("buy", "--side", help="buy | sell"),
    order_type: str = typer.Option("market", "--type"),
    price: float = typer.Option(None, "--price"),
) -> None:
    """¿Se aprobaría esta orden? Devuelve {"approved":bool,"reason":...} sin enviar nada."""
    def build() -> dict[str, Any]:
        gate = _gate(_check_market(market))
        with closing(gate.store):
            ev = gate.evaluate(market, symbol, side.strip().lower(), qty=qty, notional=notional,
                               order_type=order_type.strip().lower(), limit_price=price)
            return ev.compact()
    _run(build)


@risk_app.command("log-trade")
def log_trade(
    payload: str = typer.Option(..., "--json", help="Objeto JSON: nota o justificación de una operación"),
) -> None:
    """Añade una nota a logs/trades.jsonl (cadena de hashes) y avisa por Telegram si está configurado."""
    def build() -> dict[str, Any]:
        import json

        from financia2.ops import audit
        from financia2.ops.gate import AgentConfig

        try:
            data = json.loads(payload)
        except ValueError as exc:
            raise ToolError("BAD_JSON", "--json no es JSON válido") from exc
        if not isinstance(data, dict) or not data:
            raise ToolError("BAD_JSON", "--json debe ser un objeto no vacío")
        cfg = AgentConfig.from_settings(_settings())
        record = audit.append(cfg.trades_log, "note", {"note": data})
        summary = ", ".join(f"{k}={v}" for k, v in list(data.items())[:6])
        sent = audit.alert(f"Nota: {summary}", os.environ) if cfg.alerts else "disabled"
        return {"ok": True, "hash": record["hash"][:12], "alert": sent}
    _run(build)


@risk_app.command("journal")
def journal(limit: int = typer.Option(..., "--limit", min=1, max=50, help="Últimos registros a mostrar"),
            verificar: bool = typer.Option(False, "--verificar", help="Comprobar la cadena de hashes")) -> None:
    """Últimos registros de la bitácora de operaciones."""
    def build() -> dict[str, Any]:
        from financia2.ops import audit
        from financia2.ops.gate import AgentConfig

        cfg = AgentConfig.from_settings(_settings())
        out: dict[str, Any] = {"ok": True, "records": audit.tail(cfg.trades_log, limit)}
        if verificar:
            out["integrity"] = audit.verify(cfg.trades_log)
        return out
    _run(build)


@risk_app.command("pausar")
def pausar(reason: str = typer.Option(..., "--reason")) -> None:
    """Pausa todas las compras del agente (las ventas siguen permitidas)."""
    def build() -> dict[str, Any]:
        from financia2.ops import audit
        from financia2.ops.gate import AgentConfig, set_halt

        cfg = AgentConfig.from_settings(_settings())
        halt = set_halt(cfg, reason)
        audit.append(cfg.trades_log, "halt", halt)
        return {"ok": True, "halt": halt}
    _run(build)


@risk_app.command("reanudar")
def reanudar(confirmar: bool = typer.Option(False, "--confirmar", help="Obligatorio")) -> None:
    """Quita la pausa de compras. Hazlo solo tras revisar por qué se pausó."""
    def build() -> dict[str, Any]:
        from financia2.ops import audit
        from financia2.ops.gate import AgentConfig, clear_halt

        if not confirmar:
            raise ToolError("CONFIRM_REQUIRED", "Añade --confirmar para reanudar las compras")
        cfg = AgentConfig.from_settings(_settings())
        removed = clear_halt(cfg)
        audit.append(cfg.trades_log, "resume", {"was_halted": removed})
        return {"ok": True, "was_halted": removed}
    _run(build)


@risk_app.command("limits")
def limits() -> None:
    """Límites efectivos del agente, backends y modo del jurado."""
    def build() -> dict[str, Any]:
        from dataclasses import asdict

        from financia2.ops.factory import resolve_backend
        from financia2.ops.gate import AgentConfig, effective_limits
        from financia2.ops.guard import live_requests

        settings = _settings()
        cfg = AgentConfig.from_settings(settings)
        return {"ok": True, "limits": asdict(effective_limits(settings, cfg.risk_overrides)),
                "backends": {m: resolve_backend(m, settings, os.environ) for m in ("crypto", "us")},
                "jury": cfg.jury, "live_blocked_causes": live_requests(settings), "paper_only": True}
    _run(build)
