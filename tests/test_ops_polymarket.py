"""Polymarket como fuente de contexto: todo offline con respuestas HTTP simuladas."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest
from typer.testing import CliRunner

from financia2.data.providers.polymarket_provider import PolymarketProvider, parse_market
from financia2.ops import polymarket as pm
from financia2.ops.cli_market import market_app
from financia2.ops.output import ToolError, dumps

NOW = datetime(2026, 12, 28, 19, 0, tzinfo=UTC)


def raw_market(id_="101", volume=5000.0, liquidity=20000.0, **extra):
    return {"id": id_, "question": "Will Bitcoin\nreach $150k?", "outcomes": '["Yes", "No"]',
            "outcomePrices": '["0.355", "0.645"]', "clobTokenIds": '["777", "888"]', "bestBid": 0.35,
            "bestAsk": 0.36, "volumeNum": 9e6, "volume24hr": volume, "liquidityNum": liquidity,
            "active": True, "closed": False,
            "endDate": "2027-01-31T00:00:00Z", **extra}


def provider(markets=(), history=(), status=200, body=None, seen=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if status != 200:
            return httpx.Response(status)
        if body is not None:
            return httpx.Response(200, content=body)
        if request.url.path == "/public-search":
            return httpx.Response(200, json={"events": [{"title": "BTC", "markets": list(markets)}]})
        if request.url.path.startswith("/markets/"):
            return httpx.Response(200, json=markets[0])
        return httpx.Response(200, json={"data": list(history), "pagination": {"has_more": False}})

    return PolymarketProvider(client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_search_orders_filters_and_marks_as_context():
    seen = []
    markets = [raw_market("1", volume=10), raw_market("2", volume=900), raw_market("3", liquidity=5),
               raw_market("4", closed=True), raw_market("5", outcomePrices=None)]
    out = pm.search(" bitcoin ", 10, provider=provider(markets, seen=seen), now=NOW)
    assert [r[0] for r in out["rows"]] == ["2", "1"]
    assert dict(zip(out["cols"], out["rows"][0], strict=True)) == {
        "id": "2", "pregunta": "Will Bitcoin reach $150k?", "resultado": "Yes", "prob": 0.355, "bid": 0.35,
        "ask": 0.36, "vol24h_usd": 900, "liq_usd": 20000, "cierre": "2027-01-31"}
    assert out["informativo"] is True and "no es señal" in out["nota"]
    assert out["total"] == 2 and out["descartados_sin_liquidez"] == 1
    assert seen[0].method == "GET" and seen[0].url.params["q"] == "bitcoin"
    assert "authorization" not in seen[0].headers


def test_search_output_is_small():
    markets = [raw_market(str(i), question="x" * 1000) for i in range(30)]
    assert len(dumps(pm.search("btc", 10, provider=provider(markets)))) < 1000 * 3.5
    assert len(dumps(pm.search("btc", 30, provider=provider(markets)))) < 8000


@pytest.mark.parametrize("bad", [
    {"outcomePrices": "no es json"}, {"outcomePrices": '["1.7", "0"]'}, {"outcomePrices": '["NaN", "0"]'},
    {"outcomes": '["Yes"]'}, {"outcomes": None}, {"id": None}])
def test_invalid_markets_are_dropped(bad):
    assert parse_market({**raw_market(), **bad}) is None


def test_search_without_liquid_markets_is_no_data():
    with pytest.raises(ToolError) as err:
        pm.search("btc", 5, provider=provider([raw_market(liquidity=1)]))
    assert err.value.code == "NO_DATA" and err.value.extra["descartados"] == 1


def test_snapshot_is_saved_in_bronze_with_ingestion_time(tmp_path):
    out = pm.search("btc", 5, provider=provider([raw_market()]), lake_root=tmp_path, now=NOW)
    files = list((tmp_path / "bronze" / "source=polymarket" / "date=2026-12-28").glob("*.ndjson"))
    assert out["guardados"] == 1 and len(files) == 1
    record = json.loads(files[0].read_text(encoding="utf-8"))
    assert record["ingestion_timestamp"] == NOW.isoformat() and record["token_id"] == "777"
    assert record["probability"] == 0.355


def test_history_sorted_deduplicated_and_limited():
    seen = []
    points = [{"timestamp": t, "price": p} for t, p in [(300, 0.3), (100, 0.1), (200, 0.2), (200, 0.25), (400, 9)]]
    out = pm.history("101", "1h", 2, provider=provider([raw_market()], points, seen=seen))
    assert out["rows"] == [[200, 0.25], [300, 0.3]] and out["resultado"] == "Yes"
    params = seen[-1].url.params
    assert (params["token_id"], params["bucket_seconds"], params["interval"]) == ("777", "3600", "1m")


@pytest.mark.parametrize(("args", "code"), [
    (("../x", "1d", 5), "BAD_MARKET"), (("1", "7m", 5), "BAD_TIMEFRAME"), (("1", "1d", 0), "BAD_LIMIT")])
def test_history_validation(args, code):
    with pytest.raises(ToolError) as err:
        pm.history(*args, provider=provider([raw_market()]))
    assert err.value.code == code


@pytest.mark.parametrize(("kwargs", "code"), [
    ({"status": 451}, "BLOCKED"), ({"status": 403}, "BLOCKED"), ({"status": 500}, "MARKET_DATA"),
    ({"body": b"<html>"}, "MARKET_DATA"), ({"body": b"[]"}, "MARKET_DATA"),
    ({"body": b'{"events":["x"]}'}, "MARKET_DATA")])
def test_bad_responses_are_tool_errors(kwargs, code):
    with pytest.raises(ToolError) as err:
        pm.search("btc", 5, provider=provider(**kwargs))
    assert err.value.code == code


def test_network_failure_is_tool_error():
    def handler(request):
        raise httpx.ConnectError("sin red")

    source = PolymarketProvider(client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(ToolError) as err:
        pm.search("btc", 5, provider=source)
    assert err.value.code == "NETWORK"


def test_cli_prints_one_json_line(monkeypatch):
    monkeypatch.setattr(pm, "PolymarketProvider", lambda: provider([raw_market()], [{"timestamp": 100, "price": 0.4}]))
    result = CliRunner().invoke(market_app, ["polymarket", "bitcoin", "--limit", "5"])
    assert result.exit_code == 0 and json.loads(result.stdout)["rows"][0][0] == "101"
    result = CliRunner().invoke(market_app, ["polymarket-historial", "101", "--limit", "5"])
    assert result.exit_code == 0 and json.loads(result.stdout)["rows"] == [[100, 0.4]]
