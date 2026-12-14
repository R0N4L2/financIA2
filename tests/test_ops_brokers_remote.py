"""Tests offline de los adaptadores remotos paper/testnet (Alpaca y ccxt)."""

from __future__ import annotations

import json
from typing import Any

import ccxt
import httpx
import pytest

from financia2.ops.alpaca_http import AlpacaClient
from financia2.ops.brokers.alpaca import AlpacaPaperBroker, parse_rfc3339_ms
from financia2.ops.brokers.base import OrderRequest, Quote
from financia2.ops.brokers.ccxt_testnet import CCXTTestnetBroker
from financia2.ops.output import ToolError

ALLOWED_HOSTS = {"paper-api.alpaca.markets", "data.alpaca.markets"}
QUOTE = Quote("SPY", 499.9, 500.1, 500.0, 1_700_000_000_000, "test")


# --- Alpaca -------------------------------------------------------------------------------
class AlpacaFake:
    """Servidor falso de Alpaca: registra peticiones y responde según (método, ruta)."""

    def __init__(self, overrides: dict[tuple[str, str], httpx.Response] | None = None):
        self.requests: list[httpx.Request] = []
        self.overrides = overrides or {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = (request.method, request.url.path)
        if key in self.overrides:
            return self.overrides[key]
        if key == ("GET", "/v2/account"):
            return httpx.Response(200, json={"currency": "USD", "equity": "100123.45", "cash": "50000",
                                             "buying_power": "200000", "last_equity": "99000.5"})
        if key == ("GET", "/v2/positions"):
            return httpx.Response(200, json=[
                {"symbol": "SPY", "qty": "10", "market_value": "5000.5", "avg_entry_price": "480.25"},
                {"symbol": "TSLA", "qty": "-3", "market_value": "-600", "avg_entry_price": None},
            ])
        if key == ("POST", "/v2/orders"):
            body = json.loads(request.content)
            return httpx.Response(200, json={
                "id": "ord-1", "client_order_id": body["client_order_id"], "symbol": body["symbol"],
                "side": body["side"], "qty": body["qty"], "type": body["type"], "status": "accepted",
                "limit_price": body.get("limit_price"), "filled_qty": "0", "filled_avg_price": None,
                "submitted_at": "2024-01-02T15:04:05.123456789Z"})
        if key == ("DELETE", "/v2/positions"):
            return httpx.Response(207, json=[{"symbol": "SPY", "status": 200, "body": {"id": "c-1"}},
                                             {"symbol": "TSLA", "status": 200, "body": {"id": "c-2"}}])
        if key == ("GET", "/v2/stocks/SPY/quotes/latest"):
            return httpx.Response(200, json={"quote": {"bp": 499.9, "ap": 0, "t": "2024-01-02T15:04:05.123456789Z"}})
        if key == ("GET", "/v2/stocks/SPY/trades/latest"):
            return httpx.Response(200, json={"trade": {"p": 500.0, "t": "2024-01-02T15:04:06Z"}})
        return httpx.Response(404, json={"message": "not found"})


def _alpaca(fake: AlpacaFake) -> AlpacaPaperBroker:
    return AlpacaPaperBroker(AlpacaClient("key", "secret", transport=httpx.MockTransport(fake)))


def _order(**kwargs: Any) -> OrderRequest:
    base = {"market": "us", "symbol": "SPY", "side": "buy", "qty": 2.5, "client_order_id": "cid-123"}
    return OrderRequest(**(base | kwargs))


def test_alpaca_account_parsing():
    fake = AlpacaFake()
    snap = _alpaca(fake).account()
    assert snap.backend == "alpaca_paper" and snap.currency == "USD"
    assert snap.equity == 100123.45 and snap.cash == 50000.0 and snap.buying_power == 200000.0
    assert snap.day_start_equity == 99000.5
    assert snap.position("SPY").qty == 10.0 and snap.position("SPY").avg_price == 480.25
    assert snap.position("TSLA").qty == -3.0 and snap.position("TSLA").avg_price is None
    assert snap.gross_exposure() == pytest.approx(5600.5)


def test_alpaca_quote_zero_ask_is_none_and_timestamp_ms():
    q = _alpaca(AlpacaFake()).quote("SPY")
    assert q.bid == 499.9 and q.ask is None and q.last == 500.0 and q.source == "alpaca:iex"
    assert q.timestamp_ms == 1704207845123
    assert parse_rfc3339_ms("2024-01-02T15:04:05+01:00") == 1704204245000
    assert parse_rfc3339_ms("garbage") is None


def test_alpaca_market_order_payload():
    fake = AlpacaFake()
    result = _alpaca(fake).submit(_order(), QUOTE, {})
    body = json.loads(fake.requests[-1].content)
    assert body == {"symbol": "SPY", "qty": "2.5", "side": "buy", "type": "market", "time_in_force": "day",
                    "client_order_id": "cid-123"}
    assert result["status"] == "accepted" and result["broker_order_id"] == "ord-1"
    assert result["client_order_id"] == "cid-123" and result["qty"] == 2.5 and result["limit_price"] is None


def test_alpaca_limit_order_payload():
    fake = AlpacaFake()
    result = _alpaca(fake).submit(_order(order_type="limit", limit_price=495.5, side="sell"), QUOTE, {})
    body = json.loads(fake.requests[-1].content)
    assert body["type"] == "limit" and body["limit_price"] == "495.5" and body["side"] == "sell"
    assert isinstance(body["qty"], str)
    assert result["limit_price"] == 495.5


def test_alpaca_duplicate_client_order_id_not_retried():
    fake = AlpacaFake({("POST", "/v2/orders"): httpx.Response(
        422, json={"code": 40010001, "message": "client_order_id must be unique"})})
    with pytest.raises(ToolError) as err:
        _alpaca(fake).submit(_order(), QUOTE, {})
    assert err.value.code == "DUPLICATE_ORDER"
    assert sum(r.method == "POST" for r in fake.requests) == 1


def test_alpaca_bad_keys():
    fake = AlpacaFake({("GET", "/v2/account"): httpx.Response(401, json={"message": "unauthorized"})})
    with pytest.raises(ToolError) as err:
        _alpaca(fake).account()
    assert err.value.code == "BROKER_AUTH"


def test_alpaca_close_all():
    fake = AlpacaFake()
    result = _alpaca(fake).close_all()
    assert result == {"status": "CLOSE_ALL_SUBMITTED", "results": [
        {"symbol": "SPY", "status": 200, "order_id": "c-1"}, {"symbol": "TSLA", "status": 200, "order_id": "c-2"}]}
    req = fake.requests[-1]
    assert req.method == "DELETE" and req.url.params["cancel_orders"] == "true"


def test_alpaca_only_paper_and_data_hosts():
    fake = AlpacaFake()
    broker = _alpaca(fake)
    broker.account()
    broker.quote("SPY")
    broker.submit(_order(), QUOTE, {})
    broker.close_all()
    hosts = {r.url.host for r in fake.requests}
    assert hosts <= ALLOWED_HOSTS and "paper-api.alpaca.markets" in hosts
    trading = [r for r in fake.requests if r.url.path.startswith(("/v2/orders", "/v2/positions", "/v2/account"))]
    assert all(r.url.host == "paper-api.alpaca.markets" for r in trading)


def test_alpaca_from_env_missing_keys():
    with pytest.raises(ToolError) as err:
        AlpacaPaperBroker.from_env({})
    assert err.value.code == "MISSING_KEYS"


# --- ccxt testnet -------------------------------------------------------------------------
class FakeExchange:
    def __init__(self, balance: dict[str, Any], *, api: Any = None, fail_sell: tuple[str, ...] = ()):
        self.urls = {"api": api or {"public": "https://testnet.binance.vision/api/v3",
                                    "private": "https://testnet.binance.vision/api/v3"}}
        self.balance = balance
        self.fail_sell = fail_sell
        self.markets = {
            "BTC/USDT": {"limits": {"amount": {"min": 0.0001}}},
            "ETH/USDT": {"limits": {"amount": {"min": 0.001}}},
            "DOGE/USDT": {"limits": {"amount": {"min": 1}}},
        }
        self.orders: list[tuple] = []
        self.cancelled: list[tuple] = []
        self.open = [{"id": "o1", "symbol": "BTC/USDT"}]

    def load_markets(self) -> dict[str, Any]:
        return self.markets

    def amount_to_precision(self, symbol: str, amount: float) -> str:
        return f"{int(amount * 10_000) / 10_000:.4f}"

    def price_to_precision(self, symbol: str, price: float) -> str:
        return f"{price:.2f}"

    def fetch_balance(self) -> dict[str, Any]:
        return self.balance

    def fetch_tickers(self, symbols: list[str]) -> dict[str, Any]:
        prices = {"BTC/USDT": 50_000.0, "ETH/USDT": 2_000.0}
        return {s: {"last": prices[s]} for s in symbols if s in prices}

    def fetch_ticker(self, symbol: str) -> dict[str, Any]:
        if symbol == "BTC/USDT":
            return {"bid": 49_990.0, "ask": 50_010.0, "last": 50_000.0, "timestamp": 1_700_000_000_000}
        raise ccxt.BadSymbol(symbol)

    def fetch_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        if symbol is None:
            raise ccxt.ArgumentsRequired("symbol required")
        return [o for o in self.open if o["symbol"] == symbol]

    def cancel_order(self, order_id: str, symbol: str | None = None) -> dict[str, Any]:
        self.cancelled.append((order_id, symbol))
        return {"id": order_id}

    def create_order(self, symbol, type, side, amount, price=None, params=None):  # noqa: A002 - firma ccxt
        if symbol in self.fail_sell:
            raise ccxt.InsufficientFunds("nope")
        self.orders.append((symbol, type, side, amount, price, params))
        return {"id": f"x-{len(self.orders)}", "status": "closed" if type == "market" else "open",
                "symbol": symbol, "side": side, "type": type, "amount": amount, "price": price,
                "filled": amount if type == "market" else 0.0, "average": 50_000.0 if type == "market" else None,
                "clientOrderId": (params or {}).get("clientOrderId"), "datetime": "2024-01-02T00:00:00.000Z"}


BAL = {"total": {"USDT": 1000.0, "BTC": 0.1, "ETH": 0.0}, "free": {"USDT": 900.0, "BTC": 0.1}}


def _ccxt(exchange: FakeExchange) -> CCXTTestnetBroker:
    return CCXTTestnetBroker("binance", "", "", exchange=exchange)


def test_ccxt_account_valuation():
    snap = _ccxt(FakeExchange(BAL)).account()
    assert snap.backend == "ccxt_testnet:binance" and snap.currency == "USDT"
    assert snap.cash == 900.0 and snap.buying_power == 900.0 and snap.day_start_equity is None
    assert [p.symbol for p in snap.positions] == ["BTC/USDT"]
    assert snap.position("BTC/USDT").market_value == pytest.approx(5000.0)
    assert snap.equity == pytest.approx(6000.0) and snap.warnings == ()


def test_ccxt_account_excludes_unpriced_assets_from_equity():
    bal = {"total": {"USDT": 10.0, "BTC": 0.1, "XYZ": 5.0}, "free": {"USDT": 10.0}}
    snap = _ccxt(FakeExchange(bal)).account()
    # Los activos sin precio (típicos del testnet) no cuentan: el capital queda subestimado (conservador).
    assert snap.equity == 5010.0 and snap.position("XYZ/USDT") is None
    assert "XYZ" in snap.warnings[0]
    assert snap.warnings and "XYZ" in snap.warnings[0]


def test_ccxt_quote():
    q = _ccxt(FakeExchange(BAL)).quote("BTC/USDT")
    assert (q.bid, q.ask, q.last, q.timestamp_ms, q.source) == (
        49_990.0, 50_010.0, 50_000.0, 1_700_000_000_000, "ccxt_testnet:binance")


def test_ccxt_submit_market_and_limit_params():
    ex = FakeExchange(BAL)
    broker = _ccxt(ex)
    order = OrderRequest("crypto", "BTC/USDT", "buy", 0.123456, client_order_id="cid-9")
    res = broker.submit(order, QUOTE, {})
    assert ex.orders[-1] == ("BTC/USDT", "market", "buy", 0.1234, None, {"clientOrderId": "cid-9"})
    assert res["status"] == "closed" and res["client_order_id"] == "cid-9" and res["filled_qty"] == 0.1234
    limit = OrderRequest("crypto", "BTC/USDT", "sell", 0.01, "limit", 49_999.987, "cid-10")
    res = broker.submit(limit, QUOTE, {})
    assert ex.orders[-1] == ("BTC/USDT", "limit", "sell", 0.01, 49_999.99, {"clientOrderId": "cid-10"})
    assert res["status"] == "open" and res["limit_price"] == 49_999.99


def test_ccxt_submit_dust_and_error_mapping():
    ex = FakeExchange(BAL, fail_sell=("ETH/USDT",))
    broker = _ccxt(ex)
    with pytest.raises(ToolError) as err:
        broker.submit(OrderRequest("crypto", "BTC/USDT", "buy", 0.00001, client_order_id="c"), QUOTE, {})
    assert err.value.code == "QTY_TOO_SMALL"
    with pytest.raises(ToolError) as err:
        broker.submit(OrderRequest("crypto", "ETH/USDT", "buy", 1, client_order_id="c"), QUOTE, {})
    assert err.value.code == "INSUFFICIENT_FUNDS"


def test_ccxt_close_all_dust_and_failing_asset():
    bal = {"total": {"USDT": 5.0, "BTC": 0.5, "ETH": 2.0, "DOGE": 0.5, "XYZ": 3.0},
           "free": {"USDT": 5.0, "BTC": 0.5, "ETH": 2.0, "DOGE": 0.5, "XYZ": 3.0}}
    ex = FakeExchange(bal, fail_sell=("ETH/USDT",))
    res = _ccxt(ex).close_all()
    assert res["status"] == "CLOSE_ALL_SUBMITTED"
    assert ex.cancelled == [("o1", "BTC/USDT")] and res["cancelled"] == ["o1"]
    assert res["results"] == [{"symbol": "BTC/USDT", "qty": 0.5, "status": "closed", "order_id": "x-1"}]
    reasons = {s["asset"]: s["reason"] for s in res["skipped"]}
    assert reasons == {"DOGE": "dust", "XYZ": "no_market"} and res["skipped_count"] == 2
    assert [e["symbol"] for e in res["errors"] if e["step"] == "sell"] == ["ETH/USDT"]


def test_ccxt_live_urls_blocked():
    with pytest.raises(ToolError) as err:
        _ccxt(FakeExchange(BAL, api={"public": "https://api.binance.com/api/v3"}))
    assert err.value.code == "LIVE_BLOCKED"
    with pytest.raises(ToolError) as err:
        _ccxt(FakeExchange(BAL, api={"public": "https://testnet.binance.vision", "sapi": "https://api.binance.com"}))
    assert err.value.code == "LIVE_BLOCKED"


def test_ccxt_url_recheck_before_submit_and_close_all():
    ex = FakeExchange(BAL)
    broker = _ccxt(ex)
    ex.urls["api"] = "https://api.binance.com"
    order = OrderRequest("crypto", "BTC/USDT", "buy", 0.01, client_order_id="c")
    for call in (lambda: broker.submit(order, QUOTE, {}), broker.close_all):
        with pytest.raises(ToolError) as err:
            call()
        assert err.value.code == "LIVE_BLOCKED"
    assert ex.orders == [] and ex.cancelled == []


def test_ccxt_from_env_reads_only_testnet_names():
    env = {"BINANCE_API_KEY": "live", "BINANCE_SECRET": "live"}
    with pytest.raises(ToolError) as err:
        CCXTTestnetBroker.from_env("binance", env)
    assert err.value.code == "MISSING_KEYS"


def test_real_ccxt_binance_uses_testnet_urls():
    broker = CCXTTestnetBroker("binance", "k", "s")
    urls = broker.exchange.urls["api"]
    assert urls["public"].startswith("https://testnet.binance.vision")
    assert all("testnet" in u or "demo" in u for u in urls.values())


@pytest.mark.parametrize(("exchange_id", "code"), [("bitstamp", "TESTNET_UNSUPPORTED"), ("bitso", "LIVE_BLOCKED")])
def test_real_ccxt_without_safe_sandbox_is_rejected(exchange_id: str, code: str):
    # bitstamp no tiene urls['test']; el "sandbox" de bitso (stage.bitso.com) no lleva marcador de testnet.
    with pytest.raises(ToolError) as err:
        CCXTTestnetBroker(exchange_id, "k", "s")
    assert err.value.code == code


def test_unknown_exchange():
    with pytest.raises(ToolError) as err:
        CCXTTestnetBroker("not_an_exchange", "k", "s")
    assert err.value.code == "UNKNOWN_EXCHANGE"
