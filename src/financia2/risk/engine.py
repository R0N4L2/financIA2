from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from enum import StrEnum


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
        if context.spread_bps > self.limits.max_spread_bps:
            reasons.append("SPREAD_TOO_WIDE")
        if context.market_data_age_seconds > self.limits.max_market_data_age_seconds:
            reasons.append("STALE_MARKET_DATA")
        if intent.side == "sell" and (not self.limits.allow_short) and intent.quantity > context.base_balance:
            reasons.append("INSUFFICIENT_BASE_BALANCE")
        if "DAILY_LOSS_LIMIT_REACHED" in reasons:
            return RiskDecision(Decision.HALT, tuple(reasons), notional)
        return RiskDecision(Decision.REJECT if reasons else Decision.APPROVE, tuple(reasons), notional)
