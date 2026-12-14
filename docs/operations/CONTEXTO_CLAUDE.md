# Arnés de los agentes: cómo se mantiene barato en contexto

FinancIA2 tiene tres tipos de agente. Cada uno recibe solo el contexto que necesita, y un test de CI
(`tests/test_harness_budget.py`) impide que vuelva a crecer.

## Mapa

| Agente | Qué carga siempre | Qué carga bajo demanda | Presupuesto |
|---|---|---|---|
| Claude Code (instalar, operar, mantener) | `CLAUDE.md` + nombre y descripción de 7 skills ≈ 1 200 tokens | cuerpo de la skill usada (150–1 160 tokens), docs | fijo ≤ 1 300; skill ≤ 1 600 |
| Herramientas del agente (`financia2 market\|broker\|risk`) | nada: son CLIs, `.mcp.json` sin servidores | una línea JSON por comando, `--limit` obligatorio (`market resumen` ≈ 320 tokens) | ver `docs/operations/AGENTE_CLI.md` |
| Jurado de decisión (5 jurados por señal) | paquete numérico mínimo por jurado (40–80 tokens) | con `jury.backend: claude`: prompt de sistema ≈ 280 tokens por jurado | paquete ≤ 300 (si se pasa, se abstiene); prompt ≤ 400 |

Evolución del contexto fijo de Claude Code: ≈ 3 770 tokens al inicio → ≈ 1 150 con 5 skills → ≈ 1 200 con
las 7 actuales (las dos de las CLIs añaden ≈ 50). Una sesión de instalación completa (reglas + skill de
instalación + prompt) ronda los 2 900 tokens, frente a ≈ 7 470 al principio.

Estimación: 1 token ≈ 3,5 caracteres. Mídelo con `python scripts/medir_contexto_claude.py`.

## Reglas para no volver a engordarlo

- `CLAUDE.md` contiene solo reglas permanentes (seguridad, permisos, arquitectura, rigor quant) y dónde
  mirar. Procedimientos largos van a una skill; referencias, a `docs/`.
- Descripción de skill: una frase que diga cuándo usarla (≤ 250 caracteres). Cuerpo ≤ 1 600 tokens.
- No dupliques: si una regla está en `CLAUDE.md`, la skill la referencia en vez de copiarla.
- Herramientas nuevas para el agente: CLI con salida JSON compacta y límite de filas antes que un servidor
  MCP, cuyas definiciones se cargarían en cada sesión. `.mcp.json` debe seguir vacío y
  `enableAllProjectMcpServers: false`.
- `.claude/settings.json` impide abrir con Read `.env`, `.venv/`, `data/lake/`, `models/artifacts/`, el
  dashboard HTML, Parquet, DuckDB y zips: son grandes, binarios o secretos. Se consultan con DuckDB/Polars o
  `financia2 market query`, mostrando resúmenes.
- Jurado: cada jurado declara los campos que usa y recibe solo esos, redondeados. El prompt de sistema del
  jurado con Claude es estable (sin fechas) para poder cachearse; hoy está por debajo del mínimo cacheable de
  Opus 5.5 (512 tokens), así que no se cachea. `max_tokens` 4096 porque el thinking siempre activo cuenta
  dentro de ese límite. Detalle en `docs/architecture/JURADO.md`.
