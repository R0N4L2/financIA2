# ADR-0004 — Jurado de agentes de decisión

- Estado: aceptada (14-dic-2026).
- Contexto: el usuario pidió «agentes de decisión como jurado» con un arnés que les permita
  «subir, actuar y salir» optimizando su contexto. Reglas no negociables: solo `paper`, Risk Engine
  determinista con la última palabra, núcleo sin LLM ni GPU, nunca bajar el listón de validación.

## Decisión

1. **Cinco jurados independientes** (`src/financia2/jury/jurors.py`): tendencia, estadístico de
   validación, gestor de riesgo, analista de régimen y abogado del diablo. Votan
   A_FAVOR / EN_CONTRA / ABSTENCION con confianza y una justificación breve.
2. **Por defecto, jurados deterministas (reglas)**: sin Internet, sin clave, sin coste, reproducibles
   y testeables. Es lo que usa un usuario no técnico.
3. **Claude como backend opcional** (`jury.backend: claude`), apagado por defecto. Exige
   `jury.llm.authorized: true` (autorización explícita de enviar a Anthropic el resumen numérico de la
   señal; nada de saldos, claves ni noticias), el extra `jurado-llm` y credenciales propias. Cualquier
   fallo, rechazo o falta de credenciales vuelve al voto de reglas. **El LLM solo puede hacer a un
   jurado más prudente**: nunca convierte un EN_CONTRA en A_FAVOR ni sube la confianza de un A_FAVOR.
   Modelo por defecto `claude-opus-5-5` con `effort: low`; no se consulta cuando la señal no propone
   entrada (ahorro).
4. **Agregador determinista** (`aggregate.py`): quórum (3), veto de estadístico y riesgo con
   confianza ≥ 0,8, voto ponderado por confianza. Veredictos APRUEBA (×1), REDUCE (×0,5), RECHAZA,
   VETO, SIN_QUORUM (×0) o NO_APLICA (salidas y señales sin tamaño: informativo, nunca bloquea una
   venta). **El jurado solo puede mantener o reducir `suggested_fraction`**; la configuración que
   pudiera aflojarlo (multiplicadores > 1, umbrales fuera de [0, 1], pesos negativos) se rechaza.
5. **Arnés efímero** (`harness.py`): instancia nueva por señal, paquete de contexto mínimo e
   inmutable con presupuesto (300 tokens estimados), ejecución en paralelo con tiempo límite, y todo
   fallo (excepción, tiempo agotado, voto mal formado, contexto excedido) se convierte en abstención,
   que con el quórum falla cerrado.
6. **Auditoría**: DuckDB `agents.jury_verdicts` y `agents.jury_votes`, más NDJSON diario en
   `data/runtime/audit/jurado/`. El informe de la señal lleva la sección `jury`.

## Alternativas descartadas

- *Solo LLM*: requeriría clave y pago, no sería reproducible y violaría «el núcleo funciona sin LLM».
- *LangGraph multiagente*: dependencia opcional pesada para cinco funciones puras; el arnés propio
  cabe en ~100 líneas y es testeable.
- *Que el jurado pueda aumentar el tamaño o aprobar señales no validadas*: bajaría el listón.

## Consecuencias

- Cada señal añade ~290 tokens de contexto en total (frente a ~6.100 del informe completo) y
  milisegundos de cómputo con reglas.
- Con Claude: ~550-600 tokens de entrada por jurado (~3.000 por señal) más la salida; el prompt de
  sistema (~330 tokens) es estable byte a byte y lleva `cache_control`, pero queda bajo el mínimo
  cacheable de Opus 5.5 (512): hoy no se cachea. `max_tokens` 4096 porque el razonamiento cuenta dentro.
- El Risk Engine no cambia y sigue validando cada orden paper.
