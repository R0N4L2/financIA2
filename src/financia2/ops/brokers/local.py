"""Broker paper local: simulador persistente en DuckDB, sin claves ni conexión a ningún broker.

Reutiliza :class:`financia2.execution.paper_broker.PaperBroker` (costes, slippage, ledger) con una
cuenta por mercado (``agent-crypto`` / ``agent-us``). Las cotizaciones vienen de datos públicos.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from financia2.execution.paper_broker import PaperBroker
from financia2.ops.brokers.base import AccountSnapshot, OrderRequest, Position, Quote, risk_symbol
from financia2.ops.output import ToolError, round_sig
from financia2.risk.engine import OrderIntent, RiskEngine
from financia2.storage.duckdb_store import DuckDBStore

QuoteFn = Callable[[str], Quote]


class LocalPaperBroker:
    def __init__(self, market: str, store: DuckDBStore, risk_engine: RiskEngine, quote_fn: QuoteFn, *,
                 initial_balances: Mapping[str, float], fees_bps: float = 10.0, slippage_bps: float = 5.0):
        if market not in ("crypto", "us"):
            raise ValueError(f"Mercado desconocido: {market}")
        self.market, self.backend = market, "local_paper"
        self.account_id = f"agent-{market}"
        self.currency = "USD" if market == "us" else next(iter(initial_balances), "USDT").upper()
        self._quote_fn = quote_fn
        self.paper = PaperBroker(store, risk_engine, account_id=self.account_id,
                                 fees_bps=fees_bps, slippage_bps=slippage_bps)
        self.paper.initialize_balances(initial_balances)

    # --- símbolos -----------------------------------------------------------------------
    def _pair(self, symbol: str) -> str:
        return risk_symbol(self.market, symbol, self.currency)

    def _symbol_of(self, asset: str) -> str:
        return asset if self.market == "us" else f"{asset}/{self.currency}"

    # --- Broker -------------------------------------------------------------------------
    def quote(self, symbol: str) -> Quote:
        return self._quote_fn(symbol)

    def account(self) -> AccountSnapshot:
        balances = self.paper.balances()
        cash = float(balances.get(self.currency, 0.0))
        positions: list[Position] = []
        warnings: list[str] = []
        for asset, qty in balances.items():
            if asset == self.currency or qty <= 0:
                continue
            symbol = self._symbol_of(asset)
            value: float | None = None
            try:
                price = self._quote_fn(symbol).last
                value = qty * price if price else None
                if value is None:
                    warnings.append(f"{symbol}: sin precio")
            except ToolError as exc:
                warnings.append(f"{symbol}: sin precio ({exc.code})")
            positions.append(Position(symbol, float(qty), value))
        values = [p.market_value for p in positions]
        equity = None if any(v is None for v in values) else cash + sum(values)
        return AccountSnapshot(self.backend, self.currency, equity, cash, cash, tuple(positions),
                               None, tuple(warnings))

    def submit(self, order: OrderRequest, quote: Quote, risk: dict[str, Any]) -> dict[str, Any]:
        if order.order_type != "market":
            raise ToolError("NOT_SUPPORTED", "El simulador local solo ejecuta órdenes a mercado")
        price = quote.reference_price(order.side)
        if not price:
            raise ToolError("NO_PRICE", "Sin precio de referencia")
        ctx = risk.get("context", {})
        result = self.paper.place_order(
            OrderIntent(self._pair(order.symbol), order.side, order.qty, price),
            portfolio_equity=ctx["equity"], gross_exposure=ctx["gross_exposure"],
            current_position_value=ctx["current_position_value"], spread_bps=ctx["spread_bps"],
            market_data_age_seconds=ctx["market_data_age_seconds"], cvar_99_1d=ctx.get("cvar_99_1d"))
        if result.get("status") != "FILLED_PAPER":
            # El PaperBroker vuelve a pasar el Risk Engine con su propio saldo: doble control.
            raise ToolError("BROKER_REJECTED", "El simulador rechazó la orden",
                            reasons=result.get("reasons") or result.get("risk", {}).get("reasons"))
        return {"status": "filled", "broker_order_id": result["order_id"], "client_order_id": order.client_order_id,
                "symbol": order.symbol, "side": order.side, "qty": order.qty, "type": "market",
                "filled_qty": order.qty, "filled_avg_price": round_sig(result["fill_price"], 8),
                "fee": round_sig(result["fee"], 6)}

    def close_all(self) -> dict[str, Any]:
        """Vende todo a precio de mercado. El interruptor de emergencia no pasa por los filtros de
        spread/frescura del Risk Engine (reducir riesgo nunca se bloquea), pero sí exige precio."""
        results: list[dict[str, Any]] = []
        for asset, qty in self.paper.balances().items():
            if asset == self.currency or qty <= 0:
                continue
            symbol = self._symbol_of(asset)
            try:
                quote = self._quote_fn(symbol)
                price = quote.reference_price("sell")
                if not price:
                    raise ToolError("NO_PRICE", "sin precio")
                results.append(self._liquidate(asset, float(qty), price, symbol))
            except ToolError as exc:
                results.append({"symbol": symbol, "status": "error", "error": exc.code})
        return {"status": "CLOSE_ALL_DONE", "results": results}

    def _liquidate(self, asset: str, qty: float, price: float, symbol: str) -> dict[str, Any]:
        fill = price * (1 - self.paper.slippage_bps / 10_000)
        notional = qty * fill
        fee = notional * self.paper.fees_bps / 10_000
        cash = float(self.paper.balances().get(self.currency, 0.0))
        order_id = str(uuid.uuid4())
        with self.paper.store.transaction() as conn:
            for a, q in ((asset, 0.0), (self.currency, cash + notional - fee)):
                conn.execute(
                    """INSERT INTO trading.paper_balances(account_id, asset, quantity) VALUES (?, ?, ?)
                       ON CONFLICT(account_id, asset) DO UPDATE SET quantity=excluded.quantity, updated_at=now()""",
                    [self.account_id, a, q])
            conn.execute(
                """INSERT INTO trading.paper_orders (order_id, account_id, symbol, side, quantity, requested_price,
                   fill_price, notional, fee, status, risk_decision_json)
                   VALUES (?, ?, ?, 'sell', ?, ?, ?, ?, ?, 'FILLED_PAPER', ?)""",
                [order_id, self.account_id, self._pair(symbol), qty, price, fill, notional, fee,
                 json.dumps({"decision": "EMERGENCY_CLOSE", "reasons": ["CLOSE_ALL"]})])
        return {"symbol": symbol, "status": "filled", "qty": qty, "price": round_sig(fill, 8)}
