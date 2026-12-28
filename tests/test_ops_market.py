"""Herramientas ``financia2 market``: todo offline con exchange, Alpaca y Yahoo falsos."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import httpx
import polars as pl
import pytest
from typer.testing import CliRunner

from financia2.ops import market as mk
from financia2.ops.alpaca_http import AlpacaClient
from financia2.ops.cli_market import market_app
from financia2.ops.output import ToolError, dumps

T0 = 1_700_000_000_000  # ms, múltiplo de 5 min


class FakeExchange:
    timeframes = {"1m": "1m", "5m": "5m", "30m": "30m", "1h": "1h", "1d": "1d"}

    def __init__(self, fail: Exception | None = None):
        self.fail = fail
        self.calls: list[tuple] = []

    def fetch_ohlcv(self, symbol, timeframe="1m", limit=100):
        self.calls.append((symbol, timeframe, limit))
        if self.fail:
            raise self.fail
        step = mk.timeframe_seconds(timeframe) * 1000
        return [[T0 + i * step, 37000.123456789 + i, 37010.5 + i * 50, 36990.25 + i * 50, 37005.987654 + i * 50,
                 12.3456789 + i] for i in range(limit)]

    def fetch_ticker(self, symbol):
        if self.fail:
            raise self.fail
        return {"symbol": symbol, "bid": 37000.1, "ask": 37000.2, "last": 37000.15, "timestamp": T0}


def fake_yahoo(calls: list | None = None, n: int = 50):
    def fetch(ticker: str, period: str, interval: str) -> pl.DataFrame:
        if calls is not None:
            calls.append((ticker, period, interval))
        start = datetime(2024, 1, 2, 14, 30, tzinfo=UTC)
        return pl.DataFrame({
            "timestamp": [start + timedelta(minutes=i) for i in range(n)],
            "open": [470.0 + i for i in range(n)], "high": [471.0 + i for i in range(n)],
            "low": [469.0 + i for i in range(n)], "close": [470.5 + i for i in range(n)],
            "volume": [1000.0] * n,
        })
    return fetch


# --- cripto -----------------------------------------------------------------------------------
def test_crypto_ohlcv_compact_shape_rounding_and_seconds():
    out = mk.crypto_ohlcv("btc-usdt", "5m", 3, exchange=FakeExchange(), now=T0 / 1000 + 3600)
    assert out["s"] == "BTC/USDT" and out["tf"] == "5m" and out["src"] == "ccxt:binance"
    assert out["cols"] == ["ts", "o", "h", "l", "c", "v"]
    assert len(out["rows"]) == 3
    first = out["rows"][0]
    assert first[0] == T0 // 1000 and isinstance(first[0], int)
    assert first[1] == 37000.1 and first[5] == 12.3457
    assert out["rows"][0][0] < out["rows"][-1][0]
    assert out["last_closed"] is True
    still_open = mk.crypto_ohlcv("BTC/USDT", "5m", 3, exchange=FakeExchange(), now=T0 / 1000 + 2 * 300 + 10)
    assert still_open["last_closed"] is False


def test_crypto_ohlcv_output_is_small():
    out = mk.crypto_ohlcv("BTC/USDT", "5m", 20, exchange=FakeExchange())
    assert len(dumps(out)) < 500 * 3.5


@pytest.mark.parametrize("limit", [0, 501, -1])
def test_crypto_ohlcv_limit_validation(limit):
    with pytest.raises(ToolError) as err:
        mk.crypto_ohlcv("BTC/USDT", "5m", limit, exchange=FakeExchange())
    assert err.value.code == "BAD_LIMIT"


def test_crypto_errors_are_tool_errors():
    import ccxt

    with pytest.raises(ToolError) as err:
        mk.crypto_ohlcv("BTC/USDT", "5m", 5, exchange=FakeExchange(fail=ccxt.NetworkError("timeout")))
    assert err.value.code == "NETWORK"
    with pytest.raises(ToolError) as err:
        mk.crypto_ohlcv("BTC/USDT", "5m", 5, exchange=FakeExchange(fail=ccxt.ExchangeError("boom")))
    assert err.value.code == "MARKET_DATA"
    with pytest.raises(ToolError) as err:
        mk.crypto_ohlcv("BTC/USDT", "3h", 5, exchange=FakeExchange())
    assert err.value.code == "BAD_TIMEFRAME"
    with pytest.raises(ToolError) as err:
        mk.crypto_ohlcv("BTC/USDT", "5m", 5, exchange_id="no-such-exchange")
    assert err.value.code == "BAD_EXCHANGE"


def test_crypto_quote():
    quote = mk.crypto_quote("BTC/USDT", exchange=FakeExchange())
    assert (quote.bid, quote.ask, quote.last, quote.timestamp_ms) == (37000.1, 37000.2, 37000.15, T0)


# --- acciones ---------------------------------------------------------------------------------
def alpaca_client() -> AlpacaClient:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/bars"):  # Alpaca devuelve desc; el cliente invierte
            return httpx.Response(200, json={"bars": [
                {"t": "2024-01-02T14:35:00Z", "o": 471.123456, "h": 472, "l": 470, "c": 471.5, "v": 900},
                {"t": "2024-01-02T14:30:00Z", "o": 470, "h": 471, "l": 469, "c": 470.5, "v": 1000}]})
        if path.endswith("/quotes/latest"):
            quote = {"bp": 470.1, "ap": 470.2, "t": "2024-01-02T14:36:01.123456789Z"}
            return httpx.Response(200, json={"quote": quote})
        if path.endswith("/trades/latest"):
            return httpx.Response(200, json={"trade": {"p": 470.15, "t": "2024-01-02T14:36:00Z"}})
        return httpx.Response(404)
    return AlpacaClient("key", "secret", transport=httpx.MockTransport(handler))


def test_stock_ohlcv_alpaca():
    out = mk.stock_ohlcv("spy", "5m", 2, client=alpaca_client())
    assert out["src"] == "alpaca:iex" and "note" not in out
    assert out["rows"][0] == [int(datetime(2024, 1, 2, 14, 30, tzinfo=UTC).timestamp()), 470, 471, 469, 470.5, 1000]
    assert out["rows"][1][1] == 471.123


def test_stock_without_keys_falls_back_to_yahoo():
    calls: list = []
    out = mk.stock_ohlcv("SPY", "1m", 10, environ={}, yahoo=fake_yahoo(calls))
    assert out["src"] == "yahoo" and out["note"] == "sin claves Alpaca: Yahoo"
    assert len(out["rows"]) == 10 and out["rows"][-1][4] == 519.5
    assert calls == [("SPY", "5d", "1m")]
    with pytest.raises(ToolError) as err:
        mk.stock_ohlcv("SPY", "4h", 10, environ={}, yahoo=fake_yahoo())
    assert err.value.code == "BAD_TIMEFRAME"


def test_yahoo_period_respects_intraday_caps():
    assert mk._yahoo_period("1m", 500) == "5d"
    assert mk._yahoo_period("5m", 500) == "1mo"
    assert mk._yahoo_period("1d", 300) == "2y"


def test_stock_quote_alpaca_and_yahoo():
    quote = mk.stock_quote("SPY", client=alpaca_client())
    assert (quote.bid, quote.ask, quote.last) == (470.1, 470.2, 470.15)
    assert quote.timestamp_ms == int(datetime(2024, 1, 2, 14, 36, 1, 123456, tzinfo=UTC).timestamp() * 1000)
    yq = mk.stock_quote("SPY", environ={}, yahoo=fake_yahoo(n=5))
    assert yq.bid is None and yq.ask is None and yq.last == 474.5 and yq.source == "yahoo"
    assert yq.timestamp_ms == int(datetime(2024, 1, 2, 14, 35, tzinfo=UTC).timestamp() * 1000)


# --- query ------------------------------------------------------------------------------------
@pytest.fixture()
def lake(tmp_path):
    folder = tmp_path / "lake" / "silver" / "asset_class=crypto" / "symbol=BTC-USDT" / "timeframe=1d" / "venue=x"
    folder.mkdir(parents=True)
    pl.DataFrame({
        "timestamp": [datetime(2024, 1, d, tzinfo=UTC) for d in range(1, 6)],
        "close": [40000.123456789 + d for d in range(5)],
        "symbol": ["BTC/USDT"] * 5, "timeframe": ["1d"] * 5,
    }).write_parquet(folder / "part-1.parquet")
    return tmp_path / "lake"


def test_query_returns_rows_and_truncation(lake):
    out = mk.query("SELECT timestamp, close, symbol FROM ohlcv ORDER BY timestamp;", 3, lake_root=lake)
    assert out["cols"] == ["timestamp", "close", "symbol"]
    assert out["n"] == 3 and out["truncated"] is True
    assert out["rows"][0][0].startswith("2024-01-01") and out["rows"][0][1] == 40000.123
    assert out["rows"][0][2] == "BTC/USDT"
    full = mk.query("select count(*) AS n from ohlcv", 10, lake_root=lake)
    assert full == {"cols": ["n"], "rows": [[5]], "n": 1, "truncated": False}


def test_query_timestamps_are_utc_in_any_pc_timezone(lake, tmp_path):
    # Proceso aparte: DuckDB fija la zona al arrancar. HOME vacío: no debe depender de extensiones descargadas.
    code = ("import sys; from financia2.ops import market as mk; "
            "print(mk.query('SELECT min(timestamp) AS t FROM ohlcv', 1, lake_root=sys.argv[1])['rows'][0][0])")
    env = {**os.environ, "TZ": "America/Argentina/Buenos_Aires", "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    out = subprocess.run([sys.executable, "-c", code, str(lake)], env=env, capture_output=True, text=True, check=True)
    assert out.stdout.startswith("2024-01-01T00:00:00")


@pytest.mark.parametrize("sql", [
    "INSERT INTO ohlcv VALUES (1)",
    "COPY (SELECT 1) TO 'x.csv'",
    "ATTACH 'other.duckdb' AS o",
    "PRAGMA version",
    "SELECT 1; SELECT 2",
    "CREATE TABLE t AS SELECT 1",
    "SET enable_external_access=true",
])
def test_query_rejects_non_select(lake, sql):
    with pytest.raises(ToolError) as err:
        mk.query(sql, 5, lake_root=lake)
    assert err.value.code == "READ_ONLY"


def test_query_blocks_files_outside_lake(lake, tmp_path):
    secret = tmp_path / "secret.csv"
    secret.write_text("a,b\n1,2\n")
    with pytest.raises(ToolError) as err:
        mk.query(f"SELECT * FROM read_csv('{secret.as_posix()}')", 5, lake_root=lake)
    assert err.value.code == "FORBIDDEN"


def test_query_empty_lake_and_limits(tmp_path):
    with pytest.raises(ToolError) as err:
        mk.query("SELECT 1", 5, lake_root=tmp_path)
    assert err.value.code == "NO_DATA"
    with pytest.raises(ToolError) as err:
        mk.query("SELECT 1", 201, lake_root=tmp_path)
    assert err.value.code == "BAD_LIMIT"


def test_query_attaches_db_read_only(lake, tmp_path):
    import duckdb

    db_path = tmp_path / "rt.duckdb"
    with duckdb.connect(str(db_path)) as conn:
        conn.execute("CREATE TABLE orders AS SELECT 1 AS id, 'filled' AS status")
    out = mk.query("SELECT id, status FROM rt.orders", 5, lake_root=lake, duckdb_path=db_path, include_db=True)
    assert out["rows"] == [[1, "filled"]]


# --- resumen ----------------------------------------------------------------------------------
def test_summary_is_informational_and_tiny():
    out = mk.summary("crypto", "BTC/USDT", ["30m", "5m"], 60, exchange=FakeExchange())
    assert out["informativo"] is True and out["nota"].startswith("Intradía no validado")
    assert [d["tf"] for d in out["tfs"]] == ["30m", "5m"]
    digest = out["tfs"][0]
    assert digest["sma_fast_vs_slow"] == "up" and digest["bars"] == 60
    assert digest["rsi14"] is not None and digest["atr_pct"] > 0 and digest["ret_pct"] > 0
    assert len(dumps(out)) < 600
    us = mk.summary("us", "SPY", ["1m"], 20, environ={}, yahoo=fake_yahoo())
    assert us["informativo"] is True and us["note"] == "sin claves Alpaca: Yahoo"


# --- CLI --------------------------------------------------------------------------------------
@pytest.fixture()
def cli_env(monkeypatch, lake, tmp_path):
    settings = tmp_path / "settings.yaml"
    settings.write_text(f"market_data:\n  default_crypto_exchange: binance\nstorage:\n"
                        f"  lake_root: '{lake.as_posix()}'\n  duckdb_path: '{(tmp_path / 'none.duckdb').as_posix()}'\n")
    monkeypatch.setenv("FINANCIA2_SETTINGS", str(settings))
    monkeypatch.setenv("ALPACA_API_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "")
    monkeypatch.delenv("FINANCIA2_EXCHANGE", raising=False)
    monkeypatch.setattr(mk, "_make_exchange", lambda exchange_id: FakeExchange())
    monkeypatch.setattr(mk, "_default_yahoo", fake_yahoo())
    return CliRunner()


def _single_json(output: str) -> dict:
    lines = output.strip().splitlines()
    assert len(lines) == 1
    return json.loads(lines[0])


def test_cli_crypto_ohlcv_prints_one_json_line(cli_env):
    result = cli_env.invoke(market_app, ["crypto-ohlcv", "BTC/USDT", "5m", "--limit", "20"])
    assert result.exit_code == 0, result.output
    payload = _single_json(result.output)
    assert payload["src"] == "ccxt:binance" and len(payload["rows"]) == 20
    assert " " not in result.output.strip()


def test_cli_errors(cli_env):
    missing = cli_env.invoke(market_app, ["crypto-ohlcv", "BTC/USDT", "5m"])
    assert missing.exit_code != 0  # --limit obligatorio
    bad = cli_env.invoke(market_app, ["crypto-ohlcv", "BTCUSDT", "5m", "--limit", "5"])
    err = _single_json(bad.output)
    assert bad.exit_code == 1 and err["ok"] is False and err["error"] == "BAD_SYMBOL"
    ro = cli_env.invoke(market_app, ["query", "DELETE FROM ohlcv", "--limit", "5"])
    assert ro.exit_code == 1 and _single_json(ro.output)["error"] == "READ_ONLY"


def test_cli_other_commands(cli_env):
    q = cli_env.invoke(market_app, ["query", "SELECT count(*) n FROM ohlcv", "--limit", "5"])
    assert q.exit_code == 0 and _single_json(q.output)["rows"] == [[5]]
    quote = cli_env.invoke(market_app, ["quote", "--market", "us", "SPY"])
    assert quote.exit_code == 0 and _single_json(quote.output)["source"] == "yahoo"
    res = cli_env.invoke(market_app, ["resumen", "--market", "crypto", "ETH/USDT", "--tf", "30m", "--tf", "5m",
                                      "--limit", "40"])
    assert res.exit_code == 0 and _single_json(res.output)["informativo"] is True
    stock = cli_env.invoke(market_app, ["stock-ohlcv", "SPY", "1m", "--limit", "5"])
    assert stock.exit_code == 0 and _single_json(stock.output)["src"] == "yahoo"
