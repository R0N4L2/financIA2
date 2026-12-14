"""Container/scheduler jobs: lake round trip, offline signals, heartbeat health, dashboard server."""
import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

pl = pytest.importorskip("polars")
pytest.importorskip("duckdb")

from test_quant_signals import synthetic_ohlcv  # noqa: E402

from financia2 import jobs  # noqa: E402
from financia2.config import DEFAULT_SETTINGS  # noqa: E402
from financia2.data.lake import MedallionLake  # noqa: E402
from financia2.signals import service  # noqa: E402


def _settings(tmp_path: Path) -> dict:
    settings = yaml.safe_load(DEFAULT_SETTINGS.read_text(encoding="utf-8"))
    settings["storage"].update({
        "root": str(tmp_path / "data"), "lake_root": str(tmp_path / "data" / "lake"),
        "runtime_root": str(tmp_path / "data" / "runtime"),
        "duckdb_path": str(tmp_path / "data" / "runtime" / "t.duckdb"),
        "duckdb_memory_limit": "512MB", "duckdb_threads": 1,
    })
    return settings


def _write_csv(frame: pl.DataFrame, path: Path) -> Path:
    frame.with_columns(pl.col("timestamp").dt.strftime("%Y-%m-%dT%H:%M:%S")).write_csv(path)
    return path


def test_silver_merge_latest_batch_wins(tmp_path):
    lake = MedallionLake(tmp_path / "lake")
    frame = synthetic_ohlcv(300)
    first = lake.write_silver_ohlcv(frame.head(200), asset_class="crypto", symbol="SYN/USDT", timeframe="1d",
                                    venue="v", source="t")
    revised = frame.slice(150, 150).with_columns(pl.col("volume") * 2)
    second = lake.write_silver_ohlcv(revised, asset_class="crypto", symbol="SYN/USDT", timeframe="1d",
                                     venue="v", source="t")
    # Make the write order unambiguous on file systems with coarse mtimes.
    import os
    os.utime(first, ns=(1, 1))
    os.utime(second, ns=(2, 2))
    merged = lake.read_silver_ohlcv(asset_class="crypto", symbol="SYN/USDT", timeframe="1d", venue="v")
    assert merged.height == 300
    assert merged["timestamp"].is_sorted() and merged["timestamp"].n_unique() == 300
    overlap = merged.filter(pl.col("timestamp") == frame["timestamp"][160])
    assert overlap["volume"][0] == pytest.approx(frame["volume"][160] * 2)


def test_load_from_lake_venue_resolution(tmp_path):
    settings = _settings(tmp_path)
    lake = MedallionLake(settings["storage"]["lake_root"])
    frame = synthetic_ohlcv(100)
    with pytest.raises(FileNotFoundError):
        service.load_from_lake(lake, "SYN/USDT", asset_class="crypto", timeframe="1d", settings=settings)
    lake.write_silver_ohlcv(frame, asset_class="crypto", symbol="SYN/USDT", timeframe="1d", venue="local",
                            source="csv")
    _, source, venue = service.load_from_lake(lake, "SYN/USDT", asset_class="crypto", timeframe="1d",
                                              settings=settings)
    assert (source, venue) == ("lake", "local")  # the only venue present
    lake.write_silver_ohlcv(frame, asset_class="crypto", symbol="SYN/USDT", timeframe="1d", venue="kraken",
                            source="ccxt")
    with pytest.raises(ValueError, match="varias fuentes"):
        service.load_from_lake(lake, "SYN/USDT", asset_class="crypto", timeframe="1d", settings=settings)
    jobs.apply_exchange(settings, "kraken")
    _, _, venue = service.load_from_lake(lake, "SYN/USDT", asset_class="crypto", timeframe="1d",
                                         settings=settings)
    assert venue == "kraken"  # the configured exchange is preferred


def test_resolve_symbols_and_exchange():
    settings = {"market_data": {"crypto_watchlist": ["A/USDT", "B/USDT", "C/USDT"], "etf_watchlist": ["SPY"],
                                "default_crypto_exchange": "binance"}}
    assert jobs.resolve_symbols(None, settings) == ["A/USDT", "B/USDT", "SPY"]
    # A single env-var string with spaces is split into symbols.
    assert jobs.resolve_symbols(["BTC/USD  SPY"], settings) == ["BTC/USD", "SPY"]
    jobs.apply_exchange(settings, "  ")
    assert settings["market_data"]["default_crypto_exchange"] == "binance"
    jobs.apply_exchange(settings, "coinbase")
    assert settings["market_data"]["default_crypto_exchange"] == "coinbase"


def test_offline_pipeline_csv_to_lake_to_signals_to_dashboard(tmp_path):
    settings = _settings(tmp_path)
    csv = _write_csv(synthetic_ohlcv(1800), tmp_path / "demo.csv")
    ingest = jobs.run_ingest(settings, ["SYN/USDT"], csv=csv, log=lambda _: None)
    assert (ingest.ok, ingest.errors) == (1, [])
    # Ingest never opens DuckDB (the container's single-writer rule).
    assert not Path(settings["storage"]["duckdb_path"]).exists()

    reports = []
    result = jobs.run_signals(settings, ["SYN/USDT", "NOPE/USDT"], source="lake", on_report=reports.append,
                              log=lambda _: None)
    assert result.ok == 1 and len(result.errors) == 1 and "NOPE/USDT" in result.errors[0]
    assert reports[0]["symbol"] == "SYN/USDT" and reports[0]["paper_only"] is True
    # Reading from the lake must not append another Silver batch.
    silver = list((Path(settings["storage"]["lake_root"]) / "silver").rglob("part-*.parquet"))
    assert len(silver) == 1

    target, count = jobs.render_dashboard(settings, tmp_path / "web" / "index.html")
    assert count == 1 and target.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")
    assert not list(target.parent.glob(".*.tmp"))


def test_ingest_csv_requires_single_symbol(tmp_path):
    with pytest.raises(ValueError):
        jobs.run_ingest(_settings(tmp_path), ["A/USDT", "B/USDT"], csv=tmp_path / "x.csv")


def test_heartbeat_health_states(tmp_path):
    beat = tmp_path / "jobs" / "ingesta.json"
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    assert jobs.check_heartbeat(beat, now)[0] is False  # not started yet

    def write(**data):
        beat.parent.mkdir(parents=True, exist_ok=True)
        beat.write_text(json.dumps(data), encoding="utf-8")

    write(state="running", started_at=(now - timedelta(minutes=5)).isoformat())
    assert jobs.check_heartbeat(beat, now)[0] is True
    write(state="running", started_at=(now - timedelta(hours=3)).isoformat())
    assert jobs.check_heartbeat(beat, now)[0] is False  # hung
    write(state="idle", errors=[], finished_at=now.isoformat(), next_run_at=(now + timedelta(hours=6)).isoformat())
    assert jobs.check_heartbeat(beat, now)[0] is True
    assert jobs.check_heartbeat(beat, now + timedelta(hours=7))[0] is False  # overdue
    write(state="idle", errors=["BTC/USDT: timeout"], next_run_at=(now + timedelta(hours=6)).isoformat())
    ok, message = jobs.check_heartbeat(beat, now)
    assert ok is False and "BTC/USDT" in message
    beat.write_text("{broken", encoding="utf-8")
    assert jobs.check_heartbeat(beat, now)[0] is False


def test_run_cycle_once_records_result(tmp_path):
    beat = tmp_path / "b.json"
    result = jobs.run_cycle("ingesta", lambda: jobs.JobResult(ok=2), beat=beat, interval_minutes=60, once=True,
                            log=lambda _: None)
    data = json.loads(beat.read_text(encoding="utf-8"))
    assert result.ok == 2 and data["state"] == "idle" and data["ok"] == 2 and data["next_run_at"] is None
    assert jobs.check_heartbeat(beat)[0] is True


def test_run_cycle_survives_errors_and_stops_on_signal(tmp_path):
    beat = tmp_path / "b.json"
    stop = threading.Event()
    calls = []

    def work():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("exchange caído")
        stop.set()
        return jobs.JobResult(ok=1)

    jobs.run_cycle("senales", work, beat=beat, interval_minutes=0.0001, once=False, stop=stop, log=lambda _: None)
    assert len(calls) == 2  # the first failure did not kill the loop
    data = json.loads(beat.read_text(encoding="utf-8"))
    assert data["state"] == "stopped" and data["ok"] == 1
    with pytest.raises(ValueError):
        jobs.run_cycle("senales", work, beat=beat, interval_minutes=0, once=True)


def _get(url: str):
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status, dict(response.headers), response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), ""


def test_dashboard_server_placeholder_headers_and_no_listing(tmp_path):
    web = tmp_path / "web"
    (web / "sub").mkdir(parents=True)
    server = jobs.make_dashboard_server(web, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        status, headers, body = _get(base + "/")
        assert status == 200 and "aún no se ha generado" in body
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert "default-src 'none'" in headers["Content-Security-Policy"]
        (web / "index.html").write_text("<!DOCTYPE html><p>FinancIA2 real</p>", encoding="utf-8")
        status, _, body = _get(base + "/")
        assert status == 200 and "FinancIA2 real" in body
        assert _get(base + "/sub/")[0] == 404  # no directory listings
        assert _get(base + "/../../etc/passwd")[0] == 404
    finally:
        server.shutdown()
        server.server_close()


def test_cli_offline_cycle(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from financia2.cli import app

    settings = _settings(tmp_path)
    settings_file = tmp_path / "settings.yaml"
    settings_file.write_text(yaml.safe_dump(settings), encoding="utf-8")
    monkeypatch.setenv("FINANCIA2_SETTINGS", str(settings_file))
    monkeypatch.delenv("FINANCIA2_SIMBOLOS", raising=False)
    csv = _write_csv(synthetic_ohlcv(1800), tmp_path / "demo.csv")
    runner = CliRunner()

    assert runner.invoke(app, ["ciclo-estado", "senales"]).exit_code == 1
    assert runner.invoke(app, ["ciclo", "otra"]).exit_code != 0
    res = runner.invoke(app, ["ingesta", "SYN/USDT", "--csv", str(csv)])
    assert res.exit_code == 0, res.output
    out = tmp_path / "web" / "index.html"
    monkeypatch.setenv("FINANCIA2_SIMBOLOS", "SYN/USDT")
    res = runner.invoke(app, ["ciclo", "senales", "--una-vez", "--salida-dashboard", str(out)])
    assert res.exit_code == 0, res.output
    assert out.exists()
    res = runner.invoke(app, ["ciclo-estado", "senales"])
    assert res.exit_code == 0, res.output


def test_offline_signals_use_reference_market_from_lake(tmp_path):
    """The risk-off reference (BTC for crypto) is read from the lake once and passed to the signal."""
    settings = _settings(tmp_path)
    for symbol, seed in (("SYN/USDT", 7), ("BTC/USDT", 11)):
        csv = _write_csv(synthetic_ohlcv(1800, seed=seed), tmp_path / f"{seed}.csv")
        assert jobs.run_ingest(settings, [symbol], csv=csv, log=lambda _: None).ok == 1
    reports, logs = [], []
    result = jobs.run_signals(settings, ["SYN/USDT", "BTC/USDT"], source="lake", save=False,
                              on_report=reports.append, log=logs.append)
    assert (result.ok, result.errors) == (2, []) and not logs
    for report in reports:
        assert "cross_asset_riskoff" in report["validation"]["strategy_universe"]


def test_signals_without_reference_still_work(tmp_path):
    settings = _settings(tmp_path)
    csv = _write_csv(synthetic_ohlcv(1800), tmp_path / "demo.csv")
    jobs.run_ingest(settings, ["SYN/USDT"], csv=csv, log=lambda _: None)
    reports, logs = [], []
    result = jobs.run_signals(settings, ["SYN/USDT"], source="lake", save=False, on_report=reports.append,
                              log=logs.append)
    assert result.ok == 1 and any("BTC/USDT" in m for m in logs)
    assert "cross_asset_riskoff" not in reports[0]["validation"]["strategy_universe"]
