from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from enum import StrEnum
from typing import Any


class Decision(StrEnum):
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    HALT = "HALT"


@dataclass(frozen=True)
class OrderIntent:
    symbol: str
    side: str
    quantity: float
    reference_price: float


@dataclass(frozen=True)
class RiskLimits:
    max_order_notional: float = 1000.0
    max_position_fraction: float = 0.10
    max_portfolio_exposure_fraction: float = 0.80
    max_daily_loss_fraction: float = 0.02
    max_spread_bps: float = 50.0
    max_market_data_age_seconds: float = 30.0
    allow_short: bool = False
    # Max 1-day 99% CVaR loss of the resulting position, as a fraction of equity. Only enforced
    # when the caller supplies ``RiskContext.cvar_99_1d``.
    max_position_cvar_fraction: float = 0.005

    @classmethod
    def from_settings(cls, risk: Mapping[str, Any] | None) -> RiskLimits:
        """Build limits from the ``risk`` section of settings.yaml (unknown keys are ignored)."""
        risk = risk or {}
        values: dict[str, Any] = {}
        for f in fields(cls):
            if f.name not in risk:
                continue
            raw = risk[f.name]
            if f.name == "allow_short":
                if not isinstance(raw, bool):
                    raise ValueError("risk.allow_short must be a boolean")
                values[f.name] = raw
                continue
            value = float(raw)
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"risk.{f.name} must be finite and non-negative")
            values[f.name] = value
        return cls(**values)


@dataclass(frozen=True)
class RiskContext:
    equity: float
    cash: float
    current_position_value: float = 0.0
    gross_exposure: float = 0.0
    daily_pnl: float = 0.0
    spread_bps: float = 0.0
    market_data_age_seconds: float = 0.0
    base_balance: float = 0.0
    # Optional 1-day 99% CVaR as a positive loss fraction per unit of notional (e.g. 0.06 = 6%).
    cvar_99_1d: float | None = None


@dataclass(frozen=True)
class RiskDecision:
    decision: Decision
    reasons: tuple[str, ...]
    order_notional: float

    def to_dict(self) -> dict:
        data = asdict(self)
        data["decision"] = self.decision.value
        return data


class RiskEngine:
    """Deterministic pre-trade controls. No model or agent can override this class."""

    def __init__(self, limits: RiskLimits):
        self.limits = limits

    def evaluate(self, intent: OrderIntent, context: RiskContext) -> RiskDecision:
        reasons: list[str] = []
        if not intent.symbol or "/" not in intent.symbol:
            reasons.append("INVALID_SYMBOL")
        if intent.side not in {"buy", "sell"}:
            reasons.append("INVALID_SIDE")
        if not math.isfinite(intent.quantity) or intent.quantity <= 0:
            reasons.append("NON_POSITIVE_OR_NON_FINITE_QUANTITY")
        if not math.isfinite(intent.reference_price) or intent.reference_price <= 0:
            reasons.append("NON_POSITIVE_OR_NON_FINITE_PRICE")
        if not math.isfinite(context.equity) or context.equity <= 0:
            reasons.append("INVALID_PORTFOLIO_EQUITY")
        if reasons:
            return RiskDecision(Decision.REJECT, tuple(reasons), 0.0)

        numeric_context = (context.equity, context.cash, context.current_position_value,
                           context.gross_exposure, context.daily_pnl, context.spread_bps,
                           context.market_data_age_seconds, context.base_balance)
        if not all(math.isfinite(value) for value in numeric_context):
            return RiskDecision(Decision.REJECT, ("NON_FINITE_RISK_CONTEXT",), 0.0)
        if min(context.cash, context.current_position_value, context.gross_exposure,
               context.spread_bps, context.market_data_age_seconds, context.base_balance) < 0:
            return RiskDecision(Decision.REJECT, ("NEGATIVE_RISK_CONTEXT",), 0.0)

        notional = intent.quantity * intent.reference_price
        if notional > self.limits.max_order_notional:
            reasons.append("MAX_ORDER_NOTIONAL_EXCEEDED")
        # Spot-long buys add exposure; sells reduce it and must remain possible during a halt.
        if intent.side == "buy":
            if context.current_position_value + notional > context.equity * self.limits.max_position_fraction:
                reasons.append("MAX_POSITION_FRACTION_EXCEEDED")
            if context.gross_exposure + notional > context.equity * self.limits.max_portfolio_exposure_fraction:
                reasons.append("MAX_PORTFOLIO_EXPOSURE_EXCEEDED")
            if context.daily_pnl <= -(context.equity * self.limits.max_daily_loss_fraction):
                reasons.append("DAILY_LOSS_LIMIT_REACHED")
            if notional > context.cash:
                reasons.append("INSUFFICIENT_QUOTE_BALANCE")
            # Optional tail-risk check. Fails closed for buys; never blocks a sell (de-risking).
            if context.cvar_99_1d is not None:
                try:
                    cvar = float(context.cvar_99_1d) if not isinstance(context.cvar_99_1d, bool) else math.nan
                except (TypeError, ValueError):
                    cvar = math.nan
                if not math.isfinite(cvar) or cvar < 0:
                    reasons.append("INVALID_TAIL_RISK_ESTIMATE")
                elif (context.current_position_value + notional) * cvar > \
                        context.equity * self.limits.max_position_cvar_fraction:
                    reasons.append("MAX_POSITION_CVAR_EXCEEDED")
        if context.spread_bps > self.limits.max_spread_bps:
            reasons.append("SPREAD_TOO_WIDE")
        if context.market_data_age_seconds > self.limits.max_market_data_age_seconds:
            reasons.append("STALE_MARKET_DATA")
        if intent.side == "sell" and (not self.limits.allow_short) and intent.quantity > context.base_balance:
            reasons.append("INSUFFICIENT_BASE_BALANCE")
        if "DAILY_LOSS_LIMIT_REACHED" in reasons:
            return RiskDecision(Decision.HALT, tuple(reasons), notional)
        return RiskDecision(Decision.REJECT if reasons else Decision.APPROVE, tuple(reasons), notional)
