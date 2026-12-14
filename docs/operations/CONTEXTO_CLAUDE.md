# Arnés de Claude Code: cómo se mantiene barato en contexto

Claude Code carga en **cada** sesión `CLAUDE.md` y el nombre + descripción de cada skill de `.claude/skills/`. El cuerpo de una skill y cualquier doc se leen solo cuando hacen falta.

| Qué | Antes | Después |
|---|---|---|
| `CLAUDE.md` | 12 490 caracteres ≈ 3 570 tokens | 3 560 caracteres ≈ 1 020 tokens |
| Descripciones de skills | ≈ 200 tokens | ≈ 130 tokens |
| **Total por sesión** | **≈ 3 770 tokens** | **≈ 1 150 tokens (−70 %)** |
| Sesión de instalación (reglas + skill + guía + prompt) | ≈ 7 470 tokens | ≈ 2 860 tokens (−62 %) |

Estimación: 1 token ≈ 3,5 caracteres. Mídelo con `python scripts/medir_contexto_claude.py`.

## Reglas para no volver a engordarlo

- `CLAUDE.md` contiene solo reglas permanentes (seguridad, permisos, arquitectura, rigor quant). Procedimientos largos van a una skill; referencias, a `docs/`.
- Descripción de skill: una frase que diga cuándo usarla (≤ 250 caracteres). Cuerpo ≤ 1 600 tokens; lo que solo sirve a una tarea va en la skill, no en `CLAUDE.md`.
- No dupliques: si una regla está en `CLAUDE.md`, la skill la referencia en vez de copiarla.
- `.claude/settings.json` impide que Claude abra con Read `.env`, `.venv/`, `data/lake/`, `models/artifacts/`, el dashboard HTML, Parquet, DuckDB y zips: son grandes, binarios o secretos. Se consultan con DuckDB/Polars mostrando resúmenes.
- `tests/test_harness_budget.py` falla en CI si el contexto fijo supera 1 300 tokens, una skill pasa de 1 600 tokens o desaparece una regla esencial.
