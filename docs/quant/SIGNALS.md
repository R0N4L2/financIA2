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
4. Estrategias deterministas registradas en `quant/strategies.py` (44 combinaciones en 13 familias): las de temporización del PR 3 (EMAs, Donchian, RSI), las familias robustas (momentum de serie temporal, conjunto de tendencias, control de volatilidad, filtro de régimen, risk-off con mercado de referencia BTC/SPY) y las de ML/estadística (logística regularizada, gradient boosting, HMM, tendencia bayesiana). La señal en vivo **selecciona solo entre las familias robustas** (`research.strategy_universe`, por defecto `robust`); todas cuentan como pruebas para el Sharpe deflactado. Detalle y resultados: [STRATEGY_RESEARCH.md](STRATEGY_RESEARCH.md).
5. Backtest: decisión al cierre de t, ejecución en la apertura de t+1, comisión + slippage sobre turnover, gap nocturno modelado.
6. Walk-forward con ventana móvil (train 1000 / test 126 barras por defecto) sobre el 85 % inicial. Cada fold elige por Sharpe *de entrenamiento* y opera el tramo siguiente; los tramos de test concatenados forman la curva OOS.
7. Holdout final (15 %) nunca usado para seleccionar: se evalúa una sola vez.
8. Señal en vivo: se re-selecciona con la ventana más reciente.
9. Persistencia: `quant.signals`, `quant.experiments` (DuckDB) y Gold `dataset=signals`.

## Criterios de promoción (`PromotionCriteria`)

- PSR fuera de muestra ≥ 0,90 (probabilidad de que el Sharpe real sea > 0, corrige asimetría y curtosis).
- **Sharpe deflactado (DSR) ≥ 0,90**: el mismo PSR pero contra el Sharpe que se esperaría del mejor de N intentos por azar. N = número efectivo de pruebas (participation ratio de la matriz de correlación de todas las estrategias registradas, con mínimo = nº de familias + 3 procedimientos de selección comparados), medido en el mismo tramo fuera de muestra y nunca en el holdout.
- Sharpe anualizado fuera de muestra ≥ 0,30.
- Sharpe del holdout > 0.
- Al menos 5 operaciones fuera de muestra.
- Caída máxima fuera de muestra no peor que comprar y mantener.

Se reporta además el DSR con N bruto (sin corregir por correlación) como referencia.

## Tamaño sugerido

Solo si la señal está VALIDADA: riesgo del 1 % del capital con stop a 2 ATR, limitado por `risk.max_position_fraction`, multiplicado por la **exposición objetivo** de la estrategia (0–100 %, en pasos de 25 %) y limitado además por el **riesgo de cola**: la pérdida esperada en el peor 1 % de los días (CVaR 99 % a 1 día) de la posición no puede superar `risk.max_position_cvar_fraction` (0,5 % del capital). El CVaR se estima con bootstrap estacionario por bloques y con un modelo Student-t bayesiano ajustado por MCMC (se usa el más conservador). El informe incluye la sección `risk` con VaR/CVaR a 1 y 10 días, intervalos de confianza de Sharpe, CAGR y caída máxima, y los diagnósticos del MCMC (R-hat, ESS). La orden, si se envía al Paper Broker, pasa igualmente por el Risk Engine, que aplica el mismo límite de CVaR cuando recibe la estimación (`cvar_99_1d`).

## Jurado de decisión

Después del tamaño sugerido, cinco jurados independientes (tendencia, estadístico, riesgo, régimen y abogado del diablo) votan sobre la señal. Su veredicto (APRUEBA, REDUCE, RECHAZA, VETO, SIN_QUORUM o NO_APLICA) **solo puede mantener o reducir** `suggested_fraction`; el tamaño anterior queda en `jury.fraction_before_jury`. Por defecto son reglas deterministas (sin IA, sin Internet); Claude es opcional y solo con autorización explícita. Detalle: `docs/architecture/JURADO.md`.

## Limitaciones conocidas

- Solo spot largo/plano (exposición 0–100 %); sin opciones reales ni cortos.
- Las exposiciones fraccionales suponen reajuste diario al peso objetivo sin coste por deriva (impacto medido: ~7 pb en 16 años).
- Sin calendario de mercado explícito para acciones (los huecos de fin de semana se toleran en la frescura).
- Un backtest positivo no demuestra rentabilidad futura.
