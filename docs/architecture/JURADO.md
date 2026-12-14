# Jurado de agentes de decisión

Cada señal de `financia2 senales` pasa por un jurado de cinco especialistas antes de guardarse.
El jurado **solo puede mantener o reducir** el tamaño sugerido; después, el Risk Engine
determinista sigue validando cualquier orden de paper trading. Decisión: `docs/decisions/ADR-0004-jurado-de-agentes.md`.

```
informe de la señal ──► arnés ──► 5 jurados en paralelo (contexto mínimo, sin estado)
                                     │ votos + justificación
                                     ▼
                         agregador determinista (quórum, veto, ponderación)
                                     │ veredicto y tamaño (≤ sugerido)
                                     ▼
             informe["jury"] ──► DuckDB + NDJSON (auditoría) ──► CLI y dashboard
                                     ▼
                    Risk Engine (última palabra en cada orden paper)
```

## Jurados

| Jurado | Mira | Veto |
|---|---|---|
| Analista de tendencia | precio vs SMA 200, EMA 20 vs 50, MACD, RSI | no |
| Estadístico de validación | validación OOS, Sharpe deflactado, PSR, holdout vs benchmark, nº de operaciones | sí |
| Gestor de riesgo | CVaR 99 % de la posición vs límite, caída máxima OOS, stop, convergencia MCMC | sí |
| Analista de régimen | volatilidad actual vs habitual, mercado alcista/bajista, colas gruesas | no |
| Abogado del diablo | datos viejos o con huecos, historia corta, pocas operaciones, bootstrap débil, sobrecompra | no |

## Veredictos

| Veredicto | Cuándo | Tamaño |
|---|---|---|
| NO_APLICA | la señal no propone entrar (VENDER, NO OPERAR o tamaño 0) | sin cambio (informativo) |
| SIN_QUORUM | menos de 3 votos válidos | 0 |
| VETO | estadístico o riesgo en contra con confianza ≥ 80 % | 0 |
| APRUEBA | puntuación ponderada ≥ 0,34 | sin cambio |
| REDUCE | 0 ≤ puntuación < 0,34 | × 0,5 |
| RECHAZA | puntuación < 0 | 0 |

Puntuación = Σ peso·confianza·(±1) / Σ peso·confianza sobre los votos no abstenidos.
Pesos por defecto: estadístico y riesgo 1,5; el resto 1,0. Todo se ajusta en `config/settings.yaml`
(sección `jury`), pero ningún ajuste permite aumentar el tamaño.

## Arnés: subir → actuar → salir

1. **Subir**: instancia nueva del jurado y paquete de contexto con solo los campos que declara
   (`needs`), redondeados a 4 cifras, plano e inmutable.
2. **Medir**: bytes y tokens estimados (`ceil(bytes/3)`, cota conservadora). Si supera
   `max_context_tokens` (300), no se ejecuta y se abstiene: nunca se trunca en silencio.
3. **Actuar**: vota en paralelo con tiempo límite (`timeout_seconds`).
4. **Salir**: se descarta la instancia; queda un registro serializable. Excepción, tiempo agotado o
   voto mal formado = abstención (con quórum, falla cerrado).

Contexto medido sobre un informe real (8.000 velas no cambian el tamaño del paquete):

| Jurado | Campos | Tokens est. |
|---|---|---|
| tendencia | 8 | 45 |
| estadístico | 8 | 55 |
| riesgo | 8 | 68 |
| régimen | 6 | 40 |
| abogado del diablo | 11 | 78 |
| **total** | | **~290** (el informe completo son ~6.100) |

## Backend con Claude (opcional)

Apagado por defecto. Para activarlo hacen falta las tres cosas:
`jury.backend: claude`, `jury.llm.authorized: true` (autorización explícita del usuario, porque se
envía el resumen numérico a un proveedor externo de pago) y credenciales propias (`ant auth login`
o `ANTHROPIC_API_KEY`), más el extra `pip install -e ".[jurado-llm]"`. Cada jurado calcula primero su
voto de reglas y el LLM **solo puede volverlo más prudente**. Sin credenciales, sin red o ante un
rechazo, vuelve al voto de reglas (`respaldo_reglas`). Uso real de tokens en `evidence` de cada voto.

## Auditoría

- `agents.jury_verdicts`: un veredicto por señal (`signal_id`, veredicto, puntuación, tamaños, tokens).
- `agents.jury_votes`: un voto por jurado (postura, confianza, peso, justificación, evidencia, latencia, resultado).
- `data/runtime/audit/jurado/fecha=AAAA-MM-DD.ndjson`: copia legible, solo se añade.

Consulta de ejemplo: `SELECT verdict, count(*) FROM agents.jury_verdicts GROUP BY 1`.
