# Herramientas del agente: `financia2 market | broker | risk`

Todo es **paper/testnet**. Cada comando imprime una sola línea de JSON (errores: `{"ok":false,"error":...}`,
código de salida 1; rechazo de riesgo: código 2). Decisiones de diseño: `docs/decisions/ADR-0005-herramientas-agente.md`.

## Datos (solo lectura)

| Comando | Qué hace |
|---|---|
| `financia2 market crypto-ohlcv BTC/USDT 5m --limit 50 [--exchange coinbase]` | Velas `[ts_s,o,h,l,c,v]` por CCXT público |
| `financia2 market stock-ohlcv SPY 1d --limit 50` | Alpaca Data si hay claves; si no, Yahoo |
| `financia2 market quote --market crypto BTC/USDT` | bid/ask/last y su hora |
| `financia2 market query "SELECT ... FROM ohlcv" --limit 50 [--db]` | SQL de solo lectura sobre el Data Lake (y la base como `rt`) |
| `financia2 market resumen --market crypto BTC/USDT --tf 30m --tf 5m --limit 100` | Resumen multitemporal **informativo** |
| `financia2 market polymarket "bitcoin" --limit 10 [--min-liquidez 1000] [--guardar]` | Probabilidades de eventos en Polymarket, **informativo** |
| `financia2 market polymarket-historial <id> --limit 30 [--tf 1d\|1h]` | Evolución de una de esas probabilidades |

**Polymarket** es solo lectura: API pública, sin cuenta, sin claves y sin ruta para apostar. Sus probabilidades son
contexto y no entran en las señales, el jurado ni el Risk Engine. `--guardar` archiva la foto con su hora en Bronze
(`source=polymarket`). Para usarla como variable de una estrategia tendría que superar la misma validación que las
demás (walk-forward, DSR, holdout). Si la red o el país bloquean el acceso, devuelve `BLOCKED`.

## Broker y riesgo

| Comando | Qué hace |
|---|---|
| `financia2 broker status --market crypto\|us` | Capital, poder de compra, posiciones, P&L del día, pausa |
| `financia2 risk check --market crypto --symbol BTC/USDT --notional 200` | `{"approved":..,"reason":..}` sin enviar nada |
| `financia2 broker order --market us --symbol SPY --side buy --notional 200 --reason "..."` | Mismo control + envío a paper/testnet + bitácora |
| `financia2 broker close-all --market crypto --confirmar` | Cierra todo y pausa las compras |
| `financia2 risk pausar --reason ...` / `risk reanudar --confirmar` | Pausa manual de compras |
| `financia2 risk log-trade --json '{"nota":"..."}'` | Nota en `logs/trades.jsonl` (+ Telegram opcional) |
| `financia2 risk journal --limit 10 --verificar` | Últimos registros y verificación de integridad |
| `financia2 risk limits` | Límites efectivos, backends y modo del jurado |

Motivos de rechazo frecuentes: `NO_SIGNAL`, `SIGNAL_NOT_VALIDATED`, `SIGNAL_STALE`, `ABOVE_SIGNAL_SUGGESTED_SIZE`,
`MAX_POSITION_FRACTION_EXCEEDED`, `DAILY_LOSS_LIMIT_REACHED`, `MAX_POSITION_CVAR_EXCEEDED`, `SPREAD_TOO_WIDE`,
`STALE_MARKET_DATA`, `AGENT_HALTED`, `LIVE_BLOCKED`, `DUPLICATE_ORDER`, `JURY_VETO`.

## Configuración

- `config/settings.yaml` → `agent_trading` (backends, saldos del simulador, overrides que solo endurecen, jurado, alertas).
- `.env` (ver `.env.example`): `ALPACA_API_KEY`/`ALPACA_SECRET_KEY` de la cuenta **paper**, `CRYPTO_TESTNET_API_KEY`/`CRYPTO_TESTNET_SECRET`
  del **testnet**, `TELEGRAM_BOT_TOKEN`/`TELEGRAM_CHAT_ID`, `FINANCIA2_THREADS`. Las claves nunca se escriben en el chat.
- Binance bloquea algunos países (también IPs de EE. UU.): usa `--exchange coinbase` o `kraken` para datos públicos.
