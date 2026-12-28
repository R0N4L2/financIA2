"""Ejecución automática: datos, señales, jurado, precios y (opcional) órdenes en el simulador.

La misma función la usan la app abierta y la tarea programada de Windows. ``due`` evita que las dos
repitan el trabajo. Las órdenes automáticas solo existen para el simulador local y pasan SIEMPRE por
``ops.gate`` (señal validada, jurado, límites de riesgo y pausa); aquí no se relaja ningún control.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from financia2 import jobs
from financia2.desktop import portfolio
from financia2.ops.factory import build_broker, is_locked, open_store, resolve_backend
from financia2.ops.gate import AgentConfig, Gate, halt_status
from financia2.ops.output import ToolError
from financia2.storage.duckdb_store import DuckDBStore

HOURS = (4, 6, 12, 24)
SIGNAL_BARS = 8000
RETRY = timedelta(minutes=30)  # espera tras una ejecución en la que falló todo
_BUY, _EXIT = {"COMPRAR", "MANTENER"}, {"VENDER", "NO OPERAR"}
_MARGIN = 0.99  # deja sitio al movimiento del precio entre el cálculo y el control de riesgo


def _path(settings: Mapping[str, Any], name: str) -> Path:
    return Path(settings["storage"]["runtime_root"]) / name


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def available_symbols(settings: Mapping[str, Any]) -> list[str]:
    md = settings["market_data"]
    return [*md.get("crypto_watchlist", []), *md.get("etf_watchlist", []), *md.get("stock_watchlist", [])]


def load_config(settings: Mapping[str, Any]) -> dict[str, Any]:
    raw = _read(_path(settings, "app_ajustes.json"))
    allowed = available_symbols(settings)
    symbols = [s for s in raw.get("symbols") or [] if s in allowed]
    return {"enabled": raw.get("enabled", True) is True,
            "hours": raw.get("hours") if raw.get("hours") in HOURS else 6,
            "simulate": raw.get("simulate", False) is True,  # apagado hasta que el usuario lo active
            "symbols": symbols or jobs.resolve_symbols(None, settings)}


def save_config(settings: Mapping[str, Any], changes: Mapping[str, Any]) -> dict[str, Any]:
    config = load_config(settings)
    for key in ("enabled", "simulate"):
        if key in changes:
            if not isinstance(changes[key], bool):
                raise ValueError(f"{key} debe ser sí o no")
            config[key] = changes[key]
    if "hours" in changes:
        if changes["hours"] not in HOURS:
            raise ValueError("Frecuencia no disponible")
        config["hours"] = changes["hours"]
    if "symbols" in changes:
        chosen = [s for s in available_symbols(settings) if s in (changes["symbols"] or [])]
        if not chosen:
            raise ValueError("Elige al menos un activo")
        config["symbols"] = chosen
    jobs._write_json_atomic(_path(settings, "app_ajustes.json"), config)
    return config


def last_run(settings: Mapping[str, Any]) -> dict[str, Any]:
    return _read(_path(settings, "app_ultima_ejecucion.json"))


def next_run(settings: Mapping[str, Any], config: Mapping[str, Any]) -> datetime | None:
    """Momento de la próxima ejecución; ``None`` si nunca se ha ejecutado (toca ya)."""
    last = last_run(settings)
    try:
        finished = datetime.fromisoformat(last["finished_at"])
    except (KeyError, TypeError, ValueError):
        return None
    return finished + (timedelta(hours=config["hours"]) if last.get("ok") else RETRY)


def due(settings: Mapping[str, Any], config: Mapping[str, Any], now: datetime | None = None) -> bool:
    if not config["enabled"]:
        return False
    planned = next_run(settings, config)
    return planned is None or (now or datetime.now(UTC)) >= planned


# --- simulador automático -------------------------------------------------------------------
def market_of(symbol: str) -> str:
    return "crypto" if "/" in symbol else "us"


def _order_for(gate: Gate, report: Mapping[str, Any]) -> dict[str, Any] | None:
    """Traduce una señal recién calculada en una orden, o ``None`` si no hay nada que hacer."""
    symbol, action = report["symbol"], report["action"]
    snapshot = gate.broker.account()
    held = snapshot.position(symbol)
    if held and held.qty > 0:
        return {"side": "sell", "qty": held.qty} if action in _EXIT else None
    fraction = float(report.get("suggested_fraction") or 0.0)
    if action not in _BUY or report["status"] != "VALIDADA" or fraction <= 0 or not snapshot.equity:
        return None
    size = min(fraction, gate.limits.max_position_fraction) * snapshot.equity
    return {"side": "buy", "notional": min(size, gate.limits.max_order_notional) * _MARGIN}


def simulate_orders(settings: Mapping[str, Any], store: DuckDBStore, reports: list[Mapping[str, Any]],
                    make_gate: Callable[[str], Gate] | None = None) -> list[dict[str, Any]]:
    make_gate = make_gate or (lambda m: Gate(settings, store, build_broker(m, settings, store)))
    results: list[dict[str, Any]] = []
    for market in ("crypto", "us"):
        chosen = [r for r in reports if market_of(r["symbol"]) == market]
        if not chosen or resolve_backend(market, settings, os.environ) != "local":
            continue  # nunca se envían órdenes automáticas a una cuenta de un broker
        gate = make_gate(market)
        for report in chosen:
            symbol = report["symbol"]
            try:
                order = _order_for(gate, report)
                if order is None:
                    continue
                result = gate.place(market, symbol, order["side"], qty=order.get("qty"),
                                    notional=order.get("notional"),
                                    justification=f"Automático: señal {report['action']} ({report['status']})")
                results.append({"symbol": symbol, "side": order["side"], "ok": bool(result["ok"]),
                                "reason": None if result["ok"] else result.get("reason")})
            except ToolError as exc:
                results.append({"symbol": symbol, "side": None, "ok": False, "reason": exc.code})
    return results


# --- ciclo completo -------------------------------------------------------------------------
def active_brokers(settings: Mapping[str, Any]) -> dict[str, str]:
    """Cuentas de práctica configuradas en ``.env``: ``{market: backend}`` (vacío si solo hay simulador)."""
    backends = {m: resolve_backend(m, settings, os.environ) for m in ("crypto", "us")}
    return {m: b for m, b in backends.items() if b != "local"}


def init_simulators(settings: Mapping[str, Any]) -> None:
    """Crea el saldo ficticio inicial de los simuladores locales (no cambia uno existente)."""
    from financia2.execution.paper_broker import PaperBroker
    from financia2.risk.engine import RiskEngine, RiskLimits

    brokers, balances = active_brokers(settings), AgentConfig.from_settings(settings).initial_balances
    store = open_store(settings)
    try:
        for market in ("crypto", "us"):
            if market not in brokers:
                PaperBroker(store, RiskEngine(RiskLimits()), account_id=f"agent-{market}"
                            ).initialize_balances(balances[market])
    finally:
        store.close()


def refresh_prices(settings: Mapping[str, Any]) -> list[str]:
    """Actualiza cotizaciones y guarda el punto del día. DuckDB no queda abierta durante la descarga."""
    brokers = active_brokers(settings)
    store = open_store(settings)
    try:
        assets = portfolio.assets_of(portfolio.load_wallets(store, settings))
    finally:
        store.close()
    quotes, errors = portfolio.fetch_quotes(assets, settings) if assets else ({}, [])
    store = open_store(settings)
    try:
        now = datetime.now(UTC)
        portfolio.save_prices(store, quotes, now)
        for market in brokers:
            try:
                snapshot = build_broker(market, settings, store).account()
                portfolio.save_broker_snapshot(store, market, snapshot, now)
            except ToolError as exc:
                errors.append(f"{portfolio.BROKER_NAMES.get(brokers[market], brokers[market])}: {exc}")
        portfolio.record_day(store, portfolio.load_wallets(store, settings, set(brokers.values())), now.date())
    finally:
        store.close()
    return errors


def run_once(settings: dict[str, Any], *, log: Callable[[str], None] = print,
             fetch: str = "descarga") -> dict[str, Any]:
    """Un ciclo completo. Los fallos se guardan en el resultado; nunca lanza por un activo concreto."""
    config = load_config(settings)
    started = datetime.now(UTC)
    reports: list[dict[str, Any]] = []
    orders: list[dict[str, Any]] = []

    def on_report(report: dict[str, Any]) -> None:
        reports.append(report)
        log(f"{report['symbol']}: {report['action']} ({report['status'].lower()})")

    jobs.apply_exchange(settings, os.environ.get("FINANCIA2_EXCHANGE"))
    log(f"Analizando {', '.join(config['symbols'])}…")
    errors: list[str] = []
    try:
        errors += jobs.run_signals(settings, config["symbols"], bars=SIGNAL_BARS, source=fetch,
                                   on_report=on_report, log=lambda _: None).errors
        paused = halt_status(AgentConfig.from_settings(settings)) is not None
        if config["simulate"] and reports:
            log("Compras en pausa: solo se permiten ventas simuladas" if paused else "Revisando el simulador…")
            store = open_store(settings)
            try:
                orders = simulate_orders(settings, store, reports)
            finally:
                store.close()
        log("Actualizando precios de las carteras…")
        errors += refresh_prices(settings)
    except Exception as exc:  # disco lleno, sin permisos…: se informa y se reintenta más tarde
        if is_locked(exc) and not reports:  # otra ventana o la tarea programada ya lo está haciendo
            log("Otro proceso de FinancIA2 está trabajando; se reintentará")
            return {"busy": True, "ok": False, "errors": [], "orders": [], "signals": 0}
        errors.append(str(exc) or type(exc).__name__)
    result = {"started_at": started.isoformat(), "finished_at": datetime.now(UTC).isoformat(),
              "ok": bool(reports), "signals": len(reports), "errors": [e[:300] for e in errors][:20],
              "orders": orders}
    jobs._write_json_atomic(_path(settings, "app_ultima_ejecucion.json"), result)
    log("Listo" if reports else "No se pudo completar el análisis")
    return result

