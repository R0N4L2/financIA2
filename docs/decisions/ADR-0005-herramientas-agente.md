# ADR-0005 — Herramientas CLI del agente (`financia2 market | broker | risk`)

- Estado: aceptada. Fecha: 2026-12.
- Relacionadas: ADR-0001 (DuckDB único motor), ADR-0002 (cómputo local), ADR-0003 (contenedores), ADR-0004 (jurado de agentes).

## Contexto

Se evaluó un prompt externo que proponía un segundo proyecto en Linux Mint con tres CLIs
(`market-cli`, `broker-cli`, `risk-cli`), `uv`, cero Docker, 2 hilos, MCP mínimo y un protocolo de
seguridad escrito en una skill. El objetivo de FinancIA2 es Windows con instalación de un clic,
con soporte de contenedores ya hecho (ADR-0003) y un único sistema de validación cuantitativa.

## Decisión

1. **Subcomandos dentro de FinancIA2**, no un proyecto aparte: `financia2 market`, `financia2 broker`,
   `financia2 risk` (typer, una línea de JSON minificado, `orjson` con respaldo estándar, tope de
   8.000 caracteres por salida, `--limit` obligatorio en las consultas de datos).
2. **Control en código, no en texto**: `broker order` llama al mismo `Gate` que `risk check`
   (`src/financia2/ops/gate.py`): bloqueo de modo real, pausa de emergencia, señal diaria VALIDADA y
   reciente para comprar (tamaño ≤ fracción sugerida, CVaR de la señal), Risk Engine con
   `settings.risk` endurecido por `agent_trading.risk_overrides` (5 % por posición, 2 % de pérdida
   diaria; los overrides solo pueden endurecer), jurado opcional que solo puede vetar e idempotencia.
3. **Sin ruta de trading real**: los adaptadores solo conocen `paper-api.alpaca.markets` y testnets
   CCXT (`set_sandbox_mode` + comprobación de URLs). `LIVE_TRADING=true`, `ALPACA_PAPER=false`,
   `CRYPTO_TESTNET=false`, `trading.mode != paper` o `real_trading_enabled` hacen fallar todas las
   órdenes. Habilitar dinero real exige cambiar el código con revisión aparte.
4. **Backends**: `auto` usa Alpaca paper / testnet CCXT si hay claves en `.env` (claves de testnet con
   nombres propios, `CRYPTO_TESTNET_*`) y, si no, el simulador local en DuckDB (sin claves).
   Datos de EE. UU. sin claves: Yahoo.
5. **Alpaca por HTTP (`httpx`)**, sin `alpaca-py` (arrastra pandas). **Alertas**: Apprise opcional
   (extra `alertas`), si no la API HTTP de Telegram; nunca bloquean.
6. **Auditoría**: `logs/trades.jsonl` con cadena de hashes (`risk journal --verificar`) y órdenes en
   `trading.agent_orders` (DuckDB, migración aditiva `0003_agent_tools`).
7. **Contexto**: `.mcp.json` vacío (0 tokens de MCP al iniciar) y dos skills cortas
   (`market-analysis`, `safe-execution`) dentro del presupuesto del arnés (tests).
8. **Hilos**: `FINANCIA2_THREADS` o `config/resource_policy.yaml` (4 por defecto en el i7 de 8 núcleos),
   aplicado a Polars/OpenMP/BLAS antes de importarlos. No 2: desaprovecharía el equipo.
9. **No se adopta `uv`** en el instalador: requeriría descargar otro binario del sistema (permiso
   aparte) y el instalador con `venv` + `pip` ya está probado en CI de Windows. Puede usarse a mano.
10. **Se mantiene Docker/Kiri** (ADR-0003).
11. **Intradía (5m/30m) solo informativo**: `market resumen` lo marca `informativo: true`; las compras
    siguen exigiendo la señal diaria validada por walk-forward.

## Consecuencias

- Hoy, con datos reales, ninguna señal supera el listón de validación, así que `broker order --side buy`
  se rechaza (`SIGNAL_NOT_VALIDATED` / `NO_SIGNAL`). Es lo esperado: no se baja el listón.
- Sin bid/ask (Yahoo) el spread no se puede medir y la orden se rechaza (fail closed); con Alpaca
  paper se usa su cotización. `close-all` no pasa por los filtros de spread/frescura.
- El jurado de ADR-0004 ya reduce el `suggested_fraction` de cada señal guardada; el gate lo respeta y,
  si lo dejó en 0, informa `SIGNAL_JURY_VETO|RECHAZA|SIN_QUORUM`. Además hay un gancho opcional en el
  momento de la orden (`financia2.ops.jury.register(...)` o entry point `financia2.jury`; modos
  `off | advisory | required` en `agent_trading.order_jury`) que solo puede vetar compras.
