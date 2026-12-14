---
name: risk-review
description: Revisar controles pre-trade y seguridad del paper trading.
---

# Risk Review

- Probar cantidad cero, negativa, NaN e infinita; precio inválido; símbolo inválido.
- Verificar notional, caja, posición, exposición, pérdidas diarias, spread y frescura de precios.
- Incluir comisiones y slippage en fills simulados.
- Usar idempotency keys y persistencia transaccional.
- El Risk Engine es determinista y no usa LLM.
- Los agentes no acceden a claves de broker ni tienen herramientas de trading real.
- Cualquier cambio de límites requiere revisión y tests explícitos.
