import copy
import json
from pathlib import Path

import pytest

from financia2.dashboard.render import render_html

FIXTURE = Path(__file__).parent / "fixtures" / "dashboard_sample.json"
EVIL = "<script>alert(1)</script>"


def _vote(juror, title, stance, confidence, rationale, veto=False, outcome="ok"):
    return {"juror": juror, "title": title, "stance": stance, "confidence": confidence, "rationale": rationale,
            "evidence": {}, "backend": "reglas", "weight": 1.0, "veto_right": veto, "context_tokens": 40,
            "context_chars": 120, "context_fields": 6, "latency_ms": 0.1, "outcome": outcome, "error": None}


def _jury(**over):
    jury = {
        "version": 1, "backend": "reglas", "verdict": "REDUCE",
        "verdict_text": "El jurado reduce el tamaño a la mitad.", "score": 0.2, "voters": 5, "min_voters": 3,
        "multiplier": 0.5, "fraction_before_jury": 0.18, "fraction_after_jury": 0.09, "applies": True,
        "veto_by": None,
        "votes": [
            _vote("tendencia", "Analista de tendencia", "A_FAVOR", 0.95, "3 de 3 indicadores alcistas."),
            _vote("estadistico", "Estadístico de validación", "A_FAVOR", 0.8, "Valida fuera de muestra.", True),
            _vote("riesgo", "Gestor de riesgo", "A_FAVOR", 0.9, EVIL, True),
            _vote("regimen", "Analista de régimen", "EN_CONTRA", 0.55, "Mercado bajista.", outcome="timeout"),
            _vote("abogado_diablo", "Abogado del diablo", "EN_CONTRA", 1.0, "Muchas combinaciones probadas."),
        ],
        "context": {"total_tokens": 296, "max_tokens_per_juror": 83, "budget_tokens_per_juror": 300, "jurors": 5},
        "deliberated_at_utc": "2026-12-14T20:54:30+00:00",
    }
    jury.update(over)
    return jury


@pytest.fixture()
def sample() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_renders_jury_section(sample):
    data = copy.deepcopy(sample)
    data["signals"][0]["jury"] = _jury()
    out = render_html(data)
    for text in ("Jurado de decisión", "Jurado: REDUCE", "El jurado reduce el tamaño a la mitad.",
                 "Tamaño: 18,0 % → 9,0 % del capital", "3 a favor · 2 en contra · 0 abstenciones",
                 "por reglas (sin IA)", "Votos del jurado", "Analista de tendencia", "Abogado del diablo",
                 "Gestor de riesgo <span class=\"muted\">(veto)</span>", "A favor", "En contra", "95 %",
                 "tardó demasiado", "Contexto usado: 296 tokens en total (máx. 83 por jurado, presupuesto 300)",
                 "Aprobadas por el jurado"):
        assert text in out, text
    assert EVIL not in out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out
    assert out.count('class="jury"') == 1


def test_veto_claude_and_note(sample):
    data = copy.deepcopy(sample)
    data["signals"][0]["jury"] = _jury(verdict="VETO", veto_by="riesgo", backend="claude", applies=True,
                                       fraction_after_jury=0.0, note=EVIL)
    out = render_html(data)
    assert "Jurado: VETO" in out
    assert "Veto de:</strong> Gestor de riesgo" in out
    assert "con IA (Claude)" in out
    assert "Tamaño: 18,0 % → 0,0 % del capital" in out
    assert EVIL not in out


def test_not_applies_hides_size(sample):
    data = copy.deepcopy(sample)
    data["signals"][0]["jury"] = _jury(verdict="NO_APLICA", applies=False)
    out = render_html(data)
    assert "Jurado: NO_APLICA" in out
    assert "Tamaño: 18,0 %" not in out


def test_old_reports_without_jury(sample):
    out = render_html(sample)
    assert "Jurado de decisión" not in out
    assert "Aprobadas por el jurado" not in out


@pytest.mark.parametrize("jury", [
    "x", None, 3, [], {},
    {"votes": None, "context": "x", "verdict": None},
    {"verdict": "RARO", "votes": ["x", None, {"stance": 5, "confidence": "abc", "title": None, "veto_right": "si"}],
     "context": {"total_tokens": "abc"}, "applies": True, "fraction_before_jury": "abc", "veto_by": "nadie"},
])
def test_malformed_jury_never_raises(sample, jury):
    data = copy.deepcopy(sample)
    data["signals"][0]["jury"] = jury
    out = render_html(data)
    assert out.startswith("<!DOCTYPE html>")
    assert "None" not in out
    assert "nan" not in out.lower().replace("financia2", "")
    if isinstance(jury, dict):
        assert "Jurado de decisión" in out
    else:
        assert "Jurado de decisión" not in out
