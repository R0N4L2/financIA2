from __future__ import annotations

import json
import uuid
from collections.abc import Mapping

from financia2.risk.engine import Decision, OrderIntent, RiskContext, RiskEngine
from financia2.storage.duckdb_store import DuckDBStore


class PaperBroker:
    """Persistent spot paper broker; all fills are simulated and fee-adjusted."""

    def __init__(self, store: DuckDBStore, risk_engine: RiskEngine, account_id: str = "primary-paper",
                 fees_bps: float = 10.0, slippage_bps: float = 5.0):
        if fees_bps < 0 or slippage_bps < 0:
            raise ValueError("fees_bps and slippage_bps must be non-negative")
        self.store, self.risk_engine, self.account_id = store, risk_engine, account_id
        self.fees_bps, self.slippage_bps = fees_bps, slippage_bps

    def initialize_balances(self, balances: Mapping[str, float]) -> None:
        with self.store.transaction() as conn:
            for asset, quantity in balances.items():
                if quantity < 0:
                    raise ValueError("Initial balances cannot be negative")
                conn.execute(
                    """INSERT INTO trading.paper_balances(account_id, asset, quantity)
                       VALUES (?, ?, ?) ON CONFLICT(account_id, asset) DO NOTHING""",
                    [self.account_id, asset.upper(), float(quantity)],
                )

    def balances(self) -> dict[str, float]:
        rows = self.store.fetchall(
            "SELECT asset, quantity FROM trading.paper_balances WHERE account_id=? ORDER BY asset",
            [self.account_id],
        )
        return {asset: quantity for asset, quantity in rows}

    def place_order(self, intent: OrderIntent, *, portfolio_equity: float,
                    gross_exposure: float, current_position_value: float | None = None,
                    spread_bps: float = 0.0,
                    market_data_age_seconds: float = 0.0,
                    cvar_99_1d: float | None = None) -> dict:
        """``cvar_99_1d``: optional 1-day 99% CVaR per unit notional (e.g. the signal report's
        ``risk.cvar_99_1d_used``); when given, the Risk Engine also enforces the tail-risk limit."""
        base, quote = intent.symbol.split("/", maxsplit=1) if "/" in intent.symbol else ("", "")
        if not base or not quote:
            return {"status": "REJECTED", "reasons": ["INVALID_SYMBOL"]}
        current = self.balances()
        cash = current.get(quote, 0.0)
        base_balance = current.get(base, 0.0)
        if current_position_value is None:
            current_position_value = base_balance * intent.reference_price
        if portfolio_equity <= 0 or gross_exposure < 0 or current_position_value < 0:
            return {"status": "REJECTED", "reasons": ["INVALID_MARK_TO_MARKET_EQUITY"]}
        context = RiskContext(
            equity=portfolio_equity, cash=cash, base_balance=base_balance,
            current_position_value=current_position_value, gross_exposure=gross_exposure,
            spread_bps=spread_bps,
            market_data_age_seconds=market_data_age_seconds, cvar_99_1d=cvar_99_1d,
        )
        decision = self.risk_engine.evaluate(intent, context)
        if decision.decision != Decision.APPROVE:
            return {"status": "REJECTED", "risk": decision.to_dict()}

        side_slippage = self.slippage_bps / 10000.0
        fill_price = intent.reference_price * (1 + side_slippage if intent.side == "buy" else 1 - side_slippage)
        notional = intent.quantity * fill_price
        fee = notional * self.fees_bps / 10000.0
        order_id = str(uuid.uuid4())
        if intent.side == "buy":
            if notional + fee > cash:
                return {"status": "REJECTED", "reasons": ["INSUFFICIENT_QUOTE_BALANCE_AFTER_COSTS"]}
            updates = [(quote, cash - notional - fee), (base, base_balance + intent.quantity)]
        else:
            if intent.quantity > base_balance:
                return {"status": "REJECTED", "reasons": ["INSUFFICIENT_BASE_BALANCE"]}
            updates = [(base, base_balance - intent.quantity), (quote, cash + notional - fee)]

        with self.store.transaction() as conn:
            for asset, quantity in updates:
                conn.execute(
                    """INSERT INTO trading.paper_balances(account_id, asset, quantity)
                       VALUES (?, ?, ?) ON CONFLICT(account_id, asset) DO UPDATE SET
                       quantity=excluded.quantity, updated_at=now()""",
                    [self.account_id, asset, quantity],
                )
            conn.execute(
                """INSERT INTO trading.paper_orders
                   (order_id, account_id, symbol, side, quantity, requested_price, fill_price,
                    notional, fee, status, risk_decision_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'FILLED_PAPER', ?)""",
                [order_id, self.account_id, intent.symbol, intent.side, intent.quantity,
                 intent.reference_price, fill_price, notional, fee, json.dumps(decision.to_dict())],
            )
        return {"order_id": order_id, "status": "FILLED_PAPER", "symbol": intent.symbol,
                "side": intent.side, "quantity": intent.quantity, "fill_price": fill_price,
                "notional": notional, "fee": fee, "risk": decision.to_dict()}
