"""El arnés de Claude Code debe seguir siendo barato en contexto y conservar las reglas clave."""

import importlib.util
import json
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("medir", RAIZ / "scripts" / "medir_contexto_claude.py")
medir = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = medir
_spec.loader.exec_module(medir)


def test_contexto_siempre_cargado_dentro_del_presupuesto():
    r = medir.medir(RAIZ)
    assert r["tokens_siempre_cargados"] <= medir.PRESUPUESTO_SIEMPRE_TOKENS, r


def test_skills_con_descripcion_corta_y_cuerpo_acotado():
    r = medir.medir(RAIZ)
    assert r["skills"], "no se encontraron skills"
    for s in r["skills"]:
        assert len(s["descripcion"]) <= medir.PRESUPUESTO_DESCRIPCION_CHARS, s["nombre"]
        assert s["tokens_cuerpo"] <= medir.PRESUPUESTO_SKILL_TOKENS, s["nombre"]


def test_claude_md_conserva_reglas_esenciales():
    texto = (RAIZ / "CLAUDE.md").read_text(encoding="utf-8")
    for regla in ["`paper`", "Risk Engine determinista", "Polars", "Parquet", "DuckDB", "ADR",
                  "--dangerously-skip-permissions", "claves de retiro", "walk-forward", "look-ahead",
                  "financia2-install", "financia2-recovery"]:
        assert regla in texto, regla


def test_settings_bloquea_lecturas_pesadas_y_secretos():
    deny = json.loads((RAIZ / ".claude" / "settings.json").read_text(encoding="utf-8"))["permissions"]["deny"]
    for regla in ["Read(/.env)", "Read(/.venv/**/*)", "Read(/data/lake/**/*)", "Read(**/*.parquet)",
                  "Read(**/*.duckdb)"]:
        assert regla in deny, regla


def test_skill_quant_mantiene_controles_de_multiple_testing():
    texto = (RAIZ / ".claude" / "skills" / "quant-research" / "SKILL.md").read_text(encoding="utf-8")
    for regla in ["holdout", "DSR", "Benjamini-Hochberg", "embargo", "nunca se baja"]:
        assert regla in texto, regla


def test_mcp_del_proyecto_sin_servidores_al_arrancar():
    """Cero tokens de MCP al iniciar: las herramientas del agente son CLIs (`financia2 market|broker|risk`)."""
    mcp = json.loads((RAIZ / ".mcp.json").read_text(encoding="utf-8"))
    assert mcp == {"mcpServers": {}}
    settings = json.loads((RAIZ / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert settings.get("enableAllProjectMcpServers") is False


def test_skills_del_agente_mantienen_las_reglas_de_seguridad():
    analisis = (RAIZ / ".claude" / "skills" / "market-analysis" / "SKILL.md").read_text(encoding="utf-8")
    for regla in ["--limit", "Parquet", "informativo", "query"]:
        assert regla in analisis, regla
    ejecucion = (RAIZ / ".claude" / "skills" / "safe-execution" / "SKILL.md").read_text(encoding="utf-8")
    pasos = ["broker status", "risk check", "broker order", "log-trade", "close-all", "VALIDADA"]
    for paso in pasos:
        assert paso in ejecucion, paso
    posiciones = [ejecucion.index(p) for p in pasos[:4]]
    assert posiciones == sorted(posiciones), "el protocolo debe ir en orden: status → check → order → log"


def test_prompts_de_los_jurados_llm_acotados():
    """Cada jurado con Claude recibe un prompt de sistema corto y estable (sin fechas ni datos variables)."""
    from financia2.jury.jurors import DEFAULT_JURORS
    from financia2.jury.llm import system_prompt

    for cls in DEFAULT_JURORS:
        texto = system_prompt(cls())
        assert medir.estimar_tokens(texto) <= 400, cls.name
        assert system_prompt(cls()) == texto, cls.name  # determinista: no rompe una futura caché
