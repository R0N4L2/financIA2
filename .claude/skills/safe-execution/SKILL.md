---
name: safe-execution
description: Protocolo obligatorio para órdenes paper/testnet con financia2 broker y risk.
---

# Ejecución segura (solo paper/testnet)

El código ya impone los límites al enviar cada orden (no se pueden saltar). Este protocolo
evita órdenes inútiles y deja trazabilidad. Solo con petición expresa del usuario para esa orden.

1. Estado: `financia2 broker status --market crypto` (o `us`). Si hay `halt`, no compres: explica el motivo y pide al usuario que decida.
2. Mercado: `financia2 market resumen ...` y la señal oficial (skill market-analysis). Comprar exige la última señal del símbolo **VALIDADA** (COMPRAR/MANTENER) y reciente.
3. Riesgo: `financia2 risk check --market crypto --symbol BTC/USDT --notional 200`. Si `approved:false`, para y explica `reason`; nunca busques otro tamaño o símbolo para "colar" la orden.
4. Orden: `financia2 broker order --market crypto --symbol BTC/USDT --side buy --notional 200 --reason "<por qué, en una frase>"`. Repite internamente el control del paso 3.
5. Registro: la orden queda sola en `logs/trades.jsonl`; añade contexto con `financia2 risk log-trade --json '{"symbol":"BTC/USDT","nota":"..."}'`. Revisa con `financia2 risk journal --limit 5`.

Límites (en código, ver `financia2 risk limits`): 5 % del capital por posición, pausa de compras con 2 % de pérdida diaria, CVaR 99 % ≤ 0,5 %, spread y frescura del dato, sin cortos, idempotencia de 60 s. Las ventas que reducen riesgo siempre se permiten.

Emergencia: `financia2 broker close-all --market crypto --confirmar --reason "..."` cierra todo y pausa compras; `financia2 risk reanudar --confirmar` solo lo decide el usuario.

Nunca: pedir o usar claves por chat, activar `LIVE_TRADING`, editar límites de `settings.yaml` para aprobar una orden, ni reintentar una orden con `NETWORK` sin revisar antes `broker status` (puede haberse ejecutado).
