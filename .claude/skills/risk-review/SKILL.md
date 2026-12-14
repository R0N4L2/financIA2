---
name: risk-review
description: Revisar Risk Engine, límites, jurado y controles pre-trade.
---

# Risk Review

Límites vigentes: `financia2 risk limits`. Código: `src/financia2/risk/`, `src/financia2/ops/gate.py`, `src/financia2/jury/`.

- Probar cantidad cero, negativa, NaN e infinita; precio y símbolo inválidos.
- Verificar notional, caja, posición, exposición, pérdida diaria, CVaR de la posición, spread y frescura del precio.
- Comisiones y slippage en fills simulados; idempotency keys y persistencia transaccional.
- Risk Engine determinista, sin LLM. El jurado solo puede mantener o reducir el tamaño; nunca bloquea una venta que reduce riesgo.
- Los agentes no ven claves de broker ni tienen herramientas de trading real; `LIVE_TRADING` sigue bloqueado.
- Cambiar un límite exige revisión y tests explícitos; nunca para aprobar una orden concreta.
