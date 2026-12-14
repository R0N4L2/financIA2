"""Contrato común de los brokers paper/testnet del agente.

Un adaptador nunca decide si una orden es aceptable: eso lo hace ``financia2.ops.gate`` con el
Risk Engine determinista. El adaptador solo informa de la cuenta, cotiza y ejecuta órdenes ya
aprobadas en un entorno simulado.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

MARKETS = ("crypto", "us")
_US_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
_CRYPTO_SYMBOL = re.compile(r"^[A-Z0-9]{2,15}/[A-Z0-9]{2,10}$")


def normalize_symbol(market: str, symbol: str) -> str:
    """``crypto``: BASE/QUOTE (BTC/USDT). ``us``: ticker (SPY). Lanza ValueError si no encaja."""
    cleaned = (symbol or "").strip().upper()
    if market == "crypto":
        cleaned = cleaned.replace("-", "/")
        if not _CRYPTO_SYMBOL.match(cleaned):
            raise ValueError(f"Símbolo cripto inválido: {symbol!r} (usa BASE/QUOTE, p. ej. BTC/USDT)")
        return cleaned
    if market == "us":
        if not _US_TICKER.match(cleaned):
            raise ValueError(f"Ticker de EE. UU. inválido: {symbol!r} (p. ej. SPY)")
        return cleaned
    raise ValueError(f"Mercado desconocido: {market!r} (crypto | us)")


def risk_symbol(market: str, symbol: str, quote_currency: str = "USD") -> str:
    """El Risk Engine trabaja con pares BASE/QUOTE; un ticker de EE. UU. se trata como TICKER/USD."""
    return symbol if market == "crypto" else f"{symbol}/{quote_currency}"


@dataclass(frozen=True)
class Quote:
    symbol: str
    bid: float | None
    ask: float | None
    last: float | None
    timestamp_ms: int | None  # momento de la cotización según la fuente (UTC, ms)
    source: str

    def reference_price(self, side: str) -> float | None:
        """Precio pesimista para validar: ask al comprar, bid al vender; ``last`` si falta."""
        chosen = self.ask if side == "buy" else self.bid
        return chosen if chosen and chosen > 0 else (self.last if self.last and self.last > 0 else None)

    def spread_bps(self) -> float | None:
        if not self.bid or not self.ask or self.bid <= 0 or self.ask < self.bid:
            return None
        mid = (self.bid + self.ask) / 2
        return (self.ask - self.bid) / mid * 10_000

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Position:
    symbol: str
    qty: float
    market_value: float | None
    avg_price: float | None = None


@dataclass(frozen=True)
class AccountSnapshot:
    backend: str
    currency: str
    equity: float | None
    cash: float
    buying_power: float | None
    positions: tuple[Position, ...] = field(default_factory=tuple)
    # Capital al inicio del día según el broker (Alpaca: ``last_equity``). None = lo calcula el gate.
    day_start_equity: float | None = None
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def position(self, symbol: str) -> Position | None:
        return next((p for p in self.positions if p.symbol == symbol), None)

    def gross_exposure(self) -> float | None:
        values = [p.market_value for p in self.positions]
        if any(v is None for v in values):
            return None
        return float(sum(abs(v) for v in values))


@dataclass(frozen=True)
class OrderRequest:
    market: str
    symbol: str
    side: str  # buy | sell
    qty: float
    order_type: str = "market"  # market | limit
    limit_price: float | None = None
    client_order_id: str = ""
    justification: str = ""


class Broker(Protocol):
    backend: str
    market: str

    def account(self) -> AccountSnapshot: ...

    def quote(self, symbol: str) -> Quote: ...

    def submit(self, order: OrderRequest, quote: Quote, risk: dict[str, Any]) -> dict[str, Any]:
        """Ejecuta una orden YA aprobada por el gate. Devuelve un dict compacto con ``status``."""
        ...

    def close_all(self) -> dict[str, Any]:
        """Cancela órdenes abiertas y cierra todas las posiciones (interruptor de emergencia)."""
        ...
