---
name: quant-research
description: Diseñar o revisar backtests, señales y experimentos cuantitativos sin sesgos (walk-forward, leakage).
---

# Quant Research

1. Formular hipótesis falsables y definir benchmark antes de ejecutar.
2. Especificar universo, timeframe, horizonte en barras, calendario, periodo y costes.
3. Separar train/validation/test cronológicamente.
4. Ajustar scalers e imputadores solo con train.
5. Evitar look-ahead, survivorship y leakage de features/target.
6. Registrar dataset version, code hash, parámetros y métricas en DuckDB.
7. Medir Sharpe, Sortino, CAGR, Max Drawdown, Calmar, turnover, exposición y rendimiento por régimen.
8. Aplicar walk-forward, robustez y control de multiple testing.
9. Un resultado de VectorBT es screening; validar candidatos en LEAN antes de promoverlos.
10. Nunca crear ni ejecutar órdenes reales.
