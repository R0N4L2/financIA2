"""Adaptador de Alpaca **paper** (acciones/ETF de EE. UU.) para el gate de órdenes.

Solo habla con ``paper-api.alpaca.markets`` (órdenes y cuenta) y ``data.alpaca.markets``
(cotizaciones) a través de :class:`AlpacaClient`, que re-verifica la URL de paper en cada llamada
de trading. Las órdenes no se reintentan nunca: la idempotencia la da ``client_order_id``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from financia2.ops.alpaca_http import PAPER_TRADING_URL, AlpacaClient
from financia2.ops.brokers.base import AccountSnapshot, OrderRequest, Position, Quote
from financia2.ops.guard import assert_paper_url
from financia2.ops.output import ToolError

_PAPER_MARKERS = ("paper-api.",)
_RFC3339 = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$")


def _float(value: Any) -> float | None:
    """Convierte números/cadenas de Alpaca a float; None si falta o no es numérico."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _positive(value: Any) -> float | None:
    number = _float(value)
    return number if number is not None and number > 0 else None


def parse_rfc3339_ms(value: Any) -> int | None:
    """RFC3339 con nanosegundos (``2024-01-02T15:04:05.123456789Z``) -> epoch ms UTC."""
    if not isinstance(value, str):
        return None
    match = _RFC3339.match(value.strip())
    if not match:
        return None
    base, fraction, zone = match.groups()
    micros = (fraction or "")[:6].ljust(6, "0")
    zone = "+00:00" if zone in (None, "Z") else zone
    if len(zone) == 5:  # +0000 -> +00:00
        zone = f"{zone[:3]}:{zone[3:]}"
    try:
        moment = datetime.fromisoformat(f"{base}.{micros}{zone}")
    except ValueError:
        return None
    return int(moment.astimezone(UTC).timestamp() * 1000)


def _qty_str(value: float) -> str:
    """Cantidad como cadena decimal sin notación científica (Alpaca acepta fracciones)."""
    text = f"{float(value):.9f}".rstrip("0").rstrip(".")
    return text or "0"


class AlpacaPaperBroker:
    """Broker paper de Alpaca para el mercado ``us``."""

    backend = "alpaca_paper"
    market = "us"

    def __init__(self, client: AlpacaClient):
        self.client = client

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> AlpacaPaperBroker:
        return cls(AlpacaClient.from_env(environ))

    def _trading(self, method: str, path: str, **kwargs: Any) -> Any:
        assert_paper_url(PAPER_TRADING_URL, _PAPER_MARKERS)
        return self.client.trading(method, path, **kwargs)

    # --- cuenta y cotización ---------------------------------------------------------------
    def account(self) -> AccountSnapshot:
        acct = self._trading("GET", "/v2/account") or {}
        raw_positions = self._trading("GET", "/v2/positions") or []
        positions = tuple(
            Position(symbol=str(p.get("symbol", "")).upper(), qty=_float(p.get("qty")) or 0.0,
                     market_value=_float(p.get("market_value")), avg_price=_float(p.get("avg_entry_price")))
            for p in raw_positions
        )
        warnings: list[str] = []
        if acct.get("trading_blocked") or acct.get("account_blocked"):
            warnings.append("Alpaca indica cuenta o trading bloqueado")
        return AccountSnapshot(
            backend=self.backend, currency=str(acct.get("currency") or "USD"),
            equity=_float(acct.get("equity")), cash=_float(acct.get("cash")) or 0.0,
            buying_power=_float(acct.get("buying_power")), positions=positions,
            day_start_equity=_float(acct.get("last_equity")), warnings=tuple(warnings),
        )

    def quote(self, symbol: str) -> Quote:
        q = self.client.latest_quote(symbol)
        t = self.client.latest_trade(symbol)
        ts = parse_rfc3339_ms(q.get("t")) or parse_rfc3339_ms(t.get("t"))
        return Quote(symbol=symbol, bid=_positive(q.get("bp")), ask=_positive(q.get("ap")),
                     last=_positive(t.get("p")), timestamp_ms=ts, source=f"alpaca:{self.client.feed}")

    # --- órdenes -----------------------------------------------------------------------------
    @staticmethod
    def _compact(data: Mapping[str, Any], order: OrderRequest | None = None) -> dict[str, Any]:
        return {
            "status": data.get("status"),
            "broker_order_id": data.get("id"),
            "client_order_id": data.get("client_order_id") or (order.client_order_id if order else None),
            "symbol": data.get("symbol") or (order.symbol if order else None),
            "side": data.get("side") or (order.side if order else None),
            "qty": _float(data.get("qty")) if data.get("qty") is not None else (order.qty if order else None),
            "type": data.get("type") or data.get("order_type") or (order.order_type if order else None),
            "limit_price": _float(data.get("limit_price")),
            "filled_qty": _float(data.get("filled_qty")),
            "filled_avg_price": _float(data.get("filled_avg_price")),
            "submitted_at": data.get("submitted_at"),
        }

    def submit(self, order: OrderRequest, quote: Quote, risk: dict[str, Any]) -> dict[str, Any]:
        """Envía una orden ya aprobada por el gate. Un único POST, sin reintentos."""
        if order.order_type not in ("market", "limit"):
            raise ToolError("BAD_ORDER", f"Tipo de orden no soportado: {order.order_type}")
        if order.side not in ("buy", "sell"):
            raise ToolError("BAD_ORDER", f"Lado no soportado: {order.side}")
        if not order.client_order_id:
            raise ToolError("BAD_ORDER", "Falta client_order_id (necesario para idempotencia)")
        body: dict[str, Any] = {
            "symbol": order.symbol, "qty": _qty_str(order.qty), "side": order.side, "type": order.order_type,
            "time_in_force": "day", "client_order_id": order.client_order_id,
        }
        if order.order_type == "limit":
            if not order.limit_price or order.limit_price <= 0:
                raise ToolError("BAD_ORDER", "Orden limitada sin precio límite válido")
            body["limit_price"] = _qty_str(order.limit_price)
        try:
            data = self._trading("POST", "/v2/orders", json=body)
        except ToolError as exc:
            if exc.code == "BROKER_ERROR" and exc.extra.get("status") == 422 and "client_order_id" in exc.message:
                raise ToolError("DUPLICATE_ORDER", "Alpaca ya tiene una orden con ese client_order_id",
                                client_order_id=order.client_order_id) from exc
            if exc.code == "NETWORK":  # estado desconocido: NO reintentar, consultar por client_order_id
                raise ToolError("NETWORK", exc.message, client_order_id=order.client_order_id,
                                hint="Estado incierto: consulta la orden por client_order_id antes de repetir") from exc
            raise
        return self._compact(data or {}, order)

    def close_all(self) -> dict[str, Any]:
        """Cancela órdenes abiertas y liquida todas las posiciones (interruptor de emergencia)."""
        payload = self._trading("DELETE", "/v2/positions", params={"cancel_orders": "true"}) or []
        results = []
        for item in payload:
            body = item.get("body") if isinstance(item.get("body"), Mapping) else {}
            results.append({"symbol": item.get("symbol"), "status": item.get("status"), "order_id": body.get("id")})
        return {"status": "CLOSE_ALL_SUBMITTED", "results": results}
