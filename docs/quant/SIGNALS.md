# Señales de compra/venta (paso 3)

Comando: `financia2 senales [SÍMBOLOS...]`. Ejemplos: `financia2 senales BTC/USDT SPY`, `financia2 senales --json ETH/USDT`.
Sin símbolos usa la watchlist de `config/settings.yaml`. Solo modo paper: no envía órdenes.

## Qué significa cada señal

| Acción | Significado |
|---|---|
| COMPRAR | La estrategia pasa de fuera a dentro del mercado: comprar en la apertura de la próxima vela. |
| MANTENER | Ya estaba dentro y sigue alcista. |
| VENDER | Estaba dentro y la estrategia sale: vender en la apertura de la próxima vela. |
| NO OPERAR | Fuera del mercado y sin señal de entrada. |

`Dirección` indica el sesgo: **CALL (alcista)**, **PUT (bajista)** o **NEUTRAL**. Como el Risk Engine no permite cortos (`allow_short: false`), un PUT en spot significa "salir / no comprar", nunca vender en corto ni comprar opciones.

`Estado`:
- **VALIDADA**: pasó todos los criterios de promoción. Se sugiere tamaño de posición.
- **SOLO INFORMATIVA**: no hay evidencia fuera de muestra suficiente; el tamaño sugerido es 0 %.

## Pipeline

1. Datos públicos de solo lectura: CCXT (cripto, paginado) o Yahoo Finance (acciones/ETF, **precios ajustados** por splits y dividendos).
2. Calidad: se elimina la vela aún abierta, se corrigen redondeos mínimos de high/low, `validate_ohlcv` rechaza el resto, se reportan huecos y frescura. Datos desactualizados → SOLO INFORMATIVA.
3. Bronze (NDJSON tal como llegó) y Silver (Parquet validado).
4. Estrategias deterministas (24 combinaciones): cruce de EMAs, ruptura Donchian, reversión RSI con filtro de tendencia. Todas causales; tests de no-lookahead.
5. Backtest: decisión al cierre de t, ejecución en la apertura de t+1, comisión + slippage sobre turnover, gap nocturno modelado.
6. Walk-forward con ventana móvil (train 1000 / test 126 barras por defecto) sobre el 85 % inicial. Cada fold elige por Sharpe *de entrenamiento* y opera el tramo siguiente; los tramos de test concatenados forman la curva OOS.
7. Holdout final (15 %) nunca usado para seleccionar: se evalúa una sola vez.
8. Señal en vivo: se re-selecciona con la ventana más reciente.
9. Persistencia: `quant.signals`, `quant.experiments` (DuckDB) y Gold `dataset=signals`.

## Criterios de promoción (`PromotionCriteria`)

- PSR fuera de muestra ≥ 0,90 (probabilidad de que el Sharpe real sea > 0, corrige asimetría y curtosis).
- Sharpe anualizado fuera de muestra ≥ 0,30.
- Sharpe del holdout > 0.
- Al menos 5 operaciones fuera de muestra.
- Caída máxima fuera de muestra no peor que comprar y mantener.

Se reporta además el **Sharpe deflactado** (DSR) frente al número de combinaciones probadas, para controlar el sesgo por pruebas múltiples.

## Tamaño sugerido

Solo si la señal está VALIDADA: riesgo del 1 % del capital con stop a 2 ATR, limitado por `risk.max_position_fraction`. La orden, si se envía al Paper Broker, pasa igualmente por el Risk Engine.

## Limitaciones conocidas

- Solo spot largo/plano; sin opciones reales ni cortos.
- Sin calendario de mercado explícito para acciones (los huecos de fin de semana se toleran en la frescura).
- Un backtest positivo no demuestra rentabilidad futura.
