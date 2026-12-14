import copy
import json
import re
from datetime import timedelta
from pathlib import Path

import pytest

from financia2.dashboard.render import PAPER_BANNER, render_html

FIXTURE = Path(__file__).parent / "fixtures" / "dashboard_sample.json"


@pytest.fixture()
def sample() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_renders_key_spanish_content(sample):
    out = render_html(sample)
    assert out.startswith("<!DOCTYPE html>")
    assert '<html lang="es">' in out
    assert "FinancIA2" in out
    assert PAPER_BANNER in out
    for text in ("COMPRAR", "NO OPERAR", "MANTENER", "VALIDADA", "SOLO INFORMATIVA", "Comprar y mantener",
                 "Por qué no está validada", "Cartera paper", "Órdenes recientes", "Historial de señales",
                 "Retorno total", "Caída máxima", "Tiempo invertido", "PSR", "Datos desactualizados",
                 "Stop (2 ATR)", "Tamaño sugerido", "Señales analizadas"):
        assert text in out, text
    assert "18,0 %" in out  # SPY suggested fraction 0.18 formatted in Spanish
    assert "PSR fuera de muestra &lt; 0.90" in out


def test_one_svg_per_signal_with_equity(sample):
    out = render_html(sample)
    with_equity = [s for s in sample["signals"] if s["validation"].get("equity")]
    assert len(with_equity) == 2
    assert out.count("<svg") == len(with_equity)
    assert out.count('role="img"') == len(with_equity)
    assert out.count(">Holdout</text>") == len(with_equity)
    assert "Sin curva disponible" in out
    assert out.count("Sin curva disponible") == len(sample["signals"]) - len(with_equity)


def test_null_metrics_render_as_dash(sample):
    out = render_html(sample)
    assert "—" in out
    assert "None" not in out
    assert "nan" not in out.lower().replace("financia2", "")


def test_xss_is_escaped(sample):
    data = copy.deepcopy(sample)
    evil = "<script>alert(1)</script>"
    data["signals"][0]["symbol"] = evil
    data["signals"][0]["validation"]["failures"].append('"><img src=x onerror=alert(1)>')
    data["history"][0]["strategy"] = evil
    data["portfolio"]["balances"][evil] = 1.0
    data["portfolio"]["account_id"] = evil
    out = render_html(data)
    assert "<script" not in out
    assert "<img" not in out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out


def test_empty_data_renders():
    for data in ({}, {"signals": [], "portfolio": {}, "history": []}, {"signals": None, "portfolio": None}):
        out = render_html(data)
        assert PAPER_BANNER in out
        assert "No hay señales todavía" in out
        assert "Todavía no hay saldos" in out
        assert "Aún no se ha simulado ninguna orden" in out
        assert "<svg" not in out


def test_no_external_resources(sample):
    out = render_html(sample)
    assert not re.search(r"""(src|href)\s*=\s*["']?\s*(https?:)?//""", out, re.IGNORECASE)
    assert "http://" not in out
    assert "https://" not in out
    assert "<script" not in out
    assert "<link" not in out


def test_cli_dashboard_end_to_end(tmp_path, monkeypatch):
    pytest.importorskip("duckdb")
    from test_quant_signals import synthetic_ohlcv
    from typer.testing import CliRunner

    import financia2.cli as cli
    from financia2.data.lake import MedallionLake
    from financia2.signals import service
    from financia2.storage.duckdb_store import DuckDBStore

    frame = synthetic_ohlcv(1600)
    now = frame["timestamp"][-1] + timedelta(days=1, hours=1)
    settings = {"research": {"final_test_fraction": 0.15}, "trading": {"fees_bps": 10, "slippage_bps": 5},
                "risk": {"max_position_fraction": 0.1}, "market_data": {}}
    clean = service.prepare_frame(frame, "1d", now)
    report = service.build_signal(clean, symbol="SYN/USDT", asset_class="crypto", timeframe="1d",
                                  settings=settings, now=now, train_bars=500, test_bars=100)
    db = tmp_path / "runtime" / "f.duckdb"
    store = DuckDBStore(db, memory_limit="512MB", threads=1)
    service.persist_signal(report, store, MedallionLake(tmp_path / "lake"))
    store.close()

    def fake_settings():
        return {"storage": {"duckdb_path": str(db), "duckdb_memory_limit": "512MB", "duckdb_threads": 1,
                            "runtime_root": str(tmp_path / "runtime")},
                "trading": {"default_account": "primary-paper"}}

    monkeypatch.setattr(cli, "load_settings", fake_settings)
    out = tmp_path / "d.html"
    result = CliRunner().invoke(cli.app, ["dashboard", "--salida", str(out), "--no-abrir"])
    assert result.exit_code == 0, result.output
    html_text = out.read_text(encoding="utf-8")
    assert "SYN/USDT" in html_text and "<svg" in html_text
