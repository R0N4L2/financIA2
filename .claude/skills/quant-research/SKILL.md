---
name: quant-research
description: Diseñar o revisar backtests, señales y experimentos cuantitativos sin sesgos.
---

# Quant Research

Detalle y resultados vigentes: `docs/quant/SIGNALS.md` y, si existe, `docs/quant/STRATEGY_RESEARCH.md`.

1. Hipótesis falsable y benchmark (comprar y mantener) definidos antes de ejecutar.
2. Especifica universo, timeframe, `horizon_bars`, calendario, periodo y costes (comisión, spread, slippage).
3. Walk-forward cronológico con holdout final intacto; nunca barajar ni mirar el test para elegir.
4. Features, scalers, imputadores y selección se ajustan solo con datos de train. En ML, purga el horizonte y deja embargo entre train y test.
5. Evita look-ahead, survivorship y leakage; prueba la causalidad perturbando el futuro y exigiendo el mismo pasado.
6. Multiple testing: registra **todas** las variantes probadas y cuéntalas en el Sharpe deflactado (DSR); entre activos corrige con Benjamini-Hochberg. Una decisión tomada tras ver datos se declara y se penaliza.
7. Mide out-of-sample Sharpe, Sortino, CAGR, caída máxima, Calmar, rotación, exposición, PSR/DSR y resultado por régimen; riesgo de cola (VaR/CVaR) cuando aplique.
8. Un umbral de validación nunca se baja para que algo "pase". Sin validar, la señal es solo informativa.
9. Registra versión de dataset, hash de código, parámetros y métricas en DuckDB.
10. VectorBT es screening; LEAN u otro motor event-driven valida antes de promover. Nunca crear ni ejecutar órdenes reales.
