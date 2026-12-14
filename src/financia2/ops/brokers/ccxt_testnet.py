"""Adaptador cripto **testnet/sandbox** vía ccxt.

Cada exchange se crea con ``set_sandbox_mode(True)`` y, antes de cualquier operación que mueva
órdenes, se comprueba que *todas* las URLs de ``exchange.urls['api']`` son de testnet/sandbox/demo
(fail closed). Las claves se leen de ``CRYPTO_TESTNET_API_KEY`` / ``CRYPTO_TESTNET_SECRET``, nunca
de los nombres de claves reales (``BINANCE_API_KEY``...), y no se imprimen.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from typing import Any

from financia2.ops.brokers.base import AccountSnapshot, OrderRequest, Position, Quote
from financia2.ops.guard import assert_paper_url
from financia2.ops.output import ToolError

SANDBOX_MARKERS = ("testnet", "sandbox", "demo", "test.")
_MAX_LISTED = 20


def _num(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None  # NaN -> None


def _positive(value: Any) -> float | None:
    number = _num(value)
    return number if number is not None and number > 0 else None


def _amounts(balance: Mapping[str, Any] | None, key: str) -> dict[str, float]:
    """Mapa activo -> cantidad (``total``/``free``) de un ``fetch_balance`` de ccxt."""
    raw = (balance or {}).get(key) or {}
    return {str(k).upper(): _num(v) or 0.0 for k, v in raw.items()}


def _iter_urls(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _iter_urls(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _iter_urls(item)


def map_ccxt_error(exc: Exception, **extra: Any) -> ToolError:
    """Traduce excepciones de ccxt a códigos estables de herramienta."""
    import ccxt

    name = type(exc).__name__
    detail = str(exc)[:200]
    if isinstance(exc, ccxt.DuplicateOrderId):
        return ToolError("DUPLICATE_ORDER", detail, **extra)
    if isinstance(exc, ccxt.AuthenticationError | ccxt.PermissionDenied | ccxt.AccountSuspended):
        return ToolError("BROKER_AUTH", "El exchange rechazó las claves de testnet", exc=name, **extra)
    if isinstance(exc, ccxt.InsufficientFunds):
        return ToolError("INSUFFICIENT_FUNDS", detail, **extra)
    if isinstance(exc, ccxt.InvalidOrder | ccxt.BadSymbol):
        return ToolError("BROKER_REJECTED", detail, exc=name, **extra)
    if isinstance(exc, ccxt.NetworkError):
        return ToolError("NETWORK", f"El testnet no responde: {name}", **extra)
    if isinstance(exc, ccxt.NotSupported):
        return ToolError("NOT_SUPPORTED", detail, **extra)
    return ToolError("BROKER_ERROR", detail, exc=name, **extra)


class CCXTTestnetBroker:
    """Broker cripto en el sandbox/testnet de un exchange ccxt (mercado ``crypto``)."""

    market = "crypto"

    def __init__(self, exchange_id: str, api_key: str, secret: str, *, exchange: Any = None,
                 quote_currency: str = "USDT"):
        self.exchange_id = exchange_id
        self.backend = f"ccxt_testnet:{exchange_id}"
        self.quote_currency = quote_currency.upper()
        self._markets: dict[str, Any] | None = None
        if exchange is None:
            if not api_key or not secret:
                raise ToolError("MISSING_KEYS", "Faltan CRYPTO_TESTNET_API_KEY / CRYPTO_TESTNET_SECRET en .env")
            exchange = self._create_exchange(exchange_id, api_key, secret)
        self.exchange = exchange
        self._assert_sandbox()

    @staticmethod
    def _create_exchange(exchange_id: str, api_key: str, secret: str) -> Any:
        import ccxt

        cls = getattr(ccxt, exchange_id, None) if exchange_id in ccxt.exchanges else None
        if cls is None:
            raise ToolError("UNKNOWN_EXCHANGE", f"Exchange desconocido para ccxt: {exchange_id}")
        exchange = cls({"apiKey": api_key, "secret": secret, "enableRateLimit": True})
        # Algunos exchanges declaran ``urls['test'] = None``: ccxt fallaría con TypeError, no NotSupported.
        if not (exchange.urls or {}).get("test"):
            raise ToolError("TESTNET_UNSUPPORTED", f"{exchange_id} no ofrece sandbox/testnet en ccxt")
        try:
            exchange.set_sandbox_mode(True)
        except (ccxt.NotSupported, TypeError) as exc:
            raise ToolError("TESTNET_UNSUPPORTED", f"{exchange_id} no ofrece sandbox/testnet en ccxt") from exc
        # binance exige símbolo en fetch_open_orders salvo que se desactive este aviso.
        exchange.options["warnOnFetchOpenOrdersWithoutSymbol"] = False
        return exchange

    @classmethod
    def from_env(cls, exchange_id: str, environ: Mapping[str, str] | None = None, **kwargs: Any) -> CCXTTestnetBroker:
        environ = os.environ if environ is None else environ
        key = environ.get("CRYPTO_TESTNET_API_KEY", "").strip()
        secret = environ.get("CRYPTO_TESTNET_SECRET", "").strip()
        if not key or not secret:
            raise ToolError("MISSING_KEYS", "Faltan CRYPTO_TESTNET_API_KEY / CRYPTO_TESTNET_SECRET en .env")
        return cls(exchange_id, key, secret, **kwargs)

    # --- seguridad ---------------------------------------------------------------------------
    def _assert_sandbox(self) -> None:
        """Todas las URLs de la API deben ser de testnet/sandbox/demo; si no, LIVE_BLOCKED."""
        urls = getattr(self.exchange, "urls", None) or {}
        api = urls.get("api") if isinstance(urls, Mapping) else None
        found = list(_iter_urls(api))
        if not found:
            raise ToolError("LIVE_BLOCKED", "No se pudo verificar que el exchange esté en testnet")
        for url in found:
            assert_paper_url(url, SANDBOX_MARKERS)

    def _load_markets(self) -> dict[str, Any]:
        """Carga mercados una vez; tolera exchanges falsos o fallos (devuelve {})."""
        if self._markets is None:
            markets: Any = None
            loader = getattr(self.exchange, "load_markets", None)
            if callable(loader):
                try:
                    markets = loader()
                except Exception:  # sin mercados se opera sin precisión
                    markets = None
            if not markets:
                markets = getattr(self.exchange, "markets", None)
            self._markets = dict(markets) if isinstance(markets, Mapping) else {}
        return self._markets

    def _amount(self, symbol: str, amount: float) -> float:
        if symbol in self._load_markets() and hasattr(self.exchange, "amount_to_precision"):
            return float(self.exchange.amount_to_precision(symbol, amount))
        return float(amount)

    def _price(self, symbol: str, price: float) -> float:
        if symbol in self._load_markets() and hasattr(self.exchange, "price_to_precision"):
            return float(self.exchange.price_to_precision(symbol, price))
        return float(price)

    # --- cuenta y cotización ---------------------------------------------------------------
    def _prices(self, symbols: list[str]) -> dict[str, float]:
        prices: dict[str, float] = {}
        if not symbols:
            return prices
        try:
            tickers = self.exchange.fetch_tickers(symbols) or {}
            for sym in symbols:
                price = _positive((tickers.get(sym) or {}).get("last"))
                if price:
                    prices[sym] = price
        except Exception:  # se reintenta símbolo a símbolo
            pass
        for sym in symbols:
            if sym in prices:
                continue
            try:
                price = _positive((self.exchange.fetch_ticker(sym) or {}).get("last"))
            except Exception:  # sin precio: valor desconocido
                price = None
            if price:
                prices[sym] = price
        return prices

    def account(self) -> AccountSnapshot:
        try:
            balance = self.exchange.fetch_balance()
        except Exception as exc:
            raise map_ccxt_error(exc) from exc
        totals = _amounts(balance, "total")
        free = _amounts(balance, "free")
        quote = self.quote_currency
        cash_free = free.get(quote, 0.0)
        cash_total = totals.get(quote, 0.0)
        assets = sorted(a for a, qty in totals.items() if a != quote and qty > 0)
        markets = self._load_markets()
        wanted = [f"{a}/{quote}" for a in assets]
        priceable = [s for s in wanted if not markets or s in markets]
        prices = self._prices(priceable)
        positions: list[Position] = []
        unpriced: list[str] = []
        for asset, sym in zip(assets, wanted, strict=True):
            price = prices.get(sym)
            if price is None:
                # Los testnets precargan cientos de activos sin mercado en la moneda base: se excluyen
                # del capital (subestimarlo hace los límites más estrictos, nunca más laxos).
                unpriced.append(asset)
                continue
            positions.append(Position(symbol=sym, qty=totals[asset], market_value=totals[asset] * price))
        warnings: list[str] = []
        if unpriced:
            shown = ", ".join(unpriced[:10]) + ("…" if len(unpriced) > 10 else "")
            warnings.append(f"{len(unpriced)} activo(s) sin precio en {quote}, excluidos del capital: {shown}")
        equity = cash_total + sum(p.market_value or 0.0 for p in positions)
        return AccountSnapshot(backend=self.backend, currency=quote, equity=equity, cash=cash_free,
                               buying_power=cash_free, positions=tuple(positions), day_start_equity=None,
                               warnings=tuple(warnings))

    def quote(self, symbol: str) -> Quote:
        try:
            ticker = self.exchange.fetch_ticker(symbol) or {}
        except Exception as exc:
            raise map_ccxt_error(exc, symbol=symbol) from exc
        ts = ticker.get("timestamp")
        return Quote(symbol=symbol, bid=_positive(ticker.get("bid")), ask=_positive(ticker.get("ask")),
                     last=_positive(ticker.get("last")), timestamp_ms=int(ts) if ts else None,
                     source=self.backend)

    # --- órdenes -----------------------------------------------------------------------------
    @staticmethod
    def _compact(data: Mapping[str, Any], order: OrderRequest, amount: float, price: float | None) -> dict[str, Any]:
        return {
            "status": data.get("status"),
            "broker_order_id": data.get("id"),
            "client_order_id": data.get("clientOrderId") or order.client_order_id,
            "symbol": data.get("symbol") or order.symbol,
            "side": data.get("side") or order.side,
            "qty": _num(data.get("amount")) or amount,
            "type": data.get("type") or order.order_type,
            "limit_price": (_num(data.get("price")) or price) if order.order_type == "limit" else None,
            "filled_qty": _num(data.get("filled")),
            "filled_avg_price": _num(data.get("average")),
            "submitted_at": data.get("datetime"),
        }

    def submit(self, order: OrderRequest, quote: Quote, risk: dict[str, Any]) -> dict[str, Any]:
        """Envía una orden ya aprobada por el gate. Una sola llamada, sin reintentos."""
        self._assert_sandbox()
        if order.order_type not in ("market", "limit") or order.side not in ("buy", "sell"):
            raise ToolError("BAD_ORDER", f"Orden no soportada: {order.order_type}/{order.side}")
        if not order.client_order_id:
            raise ToolError("BAD_ORDER", "Falta client_order_id (necesario para idempotencia)")
        amount = self._amount(order.symbol, order.qty)
        if amount <= 0:
            raise ToolError("QTY_TOO_SMALL", "La cantidad queda en 0 tras aplicar la precisión del exchange",
                            qty=order.qty)
        price: float | None = None
        if order.order_type == "limit":
            if not order.limit_price or order.limit_price <= 0:
                raise ToolError("BAD_ORDER", "Orden limitada sin precio límite válido")
            price = self._price(order.symbol, order.limit_price)
        try:
            data = self.exchange.create_order(order.symbol, order.order_type, order.side, amount, price,
                                              params={"clientOrderId": order.client_order_id})
        except Exception as exc:
            raise map_ccxt_error(exc, client_order_id=order.client_order_id) from exc
        return self._compact(data or {}, order, amount, price)

    def _open_orders(self, symbols: list[str], errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
        try:
            return list(self.exchange.fetch_open_orders() or [])
        except Exception as exc:  # algunos exchanges exigen símbolo
            first_error = exc
        orders: list[dict[str, Any]] = []
        if not symbols:
            errors.append({"step": "fetch_open_orders", "error": type(first_error).__name__})
            return orders
        for sym in symbols:
            try:
                orders.extend(self.exchange.fetch_open_orders(sym) or [])
            except Exception as exc:
                errors.append({"step": "fetch_open_orders", "symbol": sym, "error": type(exc).__name__})
        return orders

    def close_all(self) -> dict[str, Any]:
        """Cancela órdenes abiertas y vende a mercado cada activo no-quote. Nunca falla por un activo."""
        self._assert_sandbox()
        quote = self.quote_currency
        errors: list[dict[str, Any]] = []
        markets = self._load_markets()
        try:
            balance = self.exchange.fetch_balance()
            held = [a for a, q in _amounts(balance, "total").items() if a != quote and q > 0]
        except Exception as exc:
            errors.append({"step": "fetch_balance", "error": type(exc).__name__})
            held = []
        held_symbols = [f"{a}/{quote}" for a in held if not markets or f"{a}/{quote}" in markets]

        cancelled: list[str] = []
        for o in self._open_orders(held_symbols, errors):
            try:
                self.exchange.cancel_order(o.get("id"), o.get("symbol"))
                cancelled.append(str(o.get("id")))
            except Exception as exc:
                errors.append({"step": "cancel_order", "order_id": o.get("id"), "symbol": o.get("symbol"),
                               "error": type(exc).__name__})

        try:  # tras cancelar, el saldo bloqueado pasa a libre
            free = _amounts(self.exchange.fetch_balance(), "free")
        except Exception as exc:
            errors.append({"step": "fetch_balance", "error": type(exc).__name__})
            free = {}

        results: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        for asset in sorted(a for a, q in free.items() if a != quote and q > 0):
            sym = f"{asset}/{quote}"
            if markets and sym not in markets:
                skipped.append({"asset": asset, "reason": "no_market"})
                continue
            try:
                amount = self._amount(sym, free[asset])
                limits = (markets.get(sym) or {}).get("limits") or {}
                min_amount = _num((limits.get("amount") or {}).get("min")) or 0.0
                if amount <= 0 or amount < min_amount:
                    skipped.append({"asset": asset, "reason": "dust", "qty": free[asset]})
                    continue
                data = self.exchange.create_order(sym, "market", "sell", amount, None) or {}
                results.append({"symbol": sym, "qty": amount, "status": data.get("status"),
                                "order_id": data.get("id")})
            except Exception as exc:
                errors.append({"step": "sell", "symbol": sym, "error": type(exc).__name__,
                               "msg": str(exc)[:120]})
        return {"status": "CLOSE_ALL_SUBMITTED", "cancelled": cancelled, "results": results,
                "skipped": skipped[:_MAX_LISTED], "skipped_count": len(skipped), "errors": errors}
