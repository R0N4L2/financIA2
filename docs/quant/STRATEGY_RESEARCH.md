# Investigación de estrategias: familias robustas, ML y riesgo de cola

Estado: 14-dic-2026. Datos reales públicos (Yahoo ajustado y Coinbase), 15 activos, velas diarias.
Reproducible con el workflow `Investigación cuantitativa` (`scripts/research/download_snapshot.py` +
`financia2 estudio --datos DIR`). Solo modo paper.

## Conclusión en una frase

Las familias robustas **reducen mucho la caída máxima** con un Sharpe similar al de comprar y mantener,
pero **ninguna estrategia supera de forma estadísticamente sólida al mercado** cuando se corrige por todo
lo que se ha probado. Solo MSFT pasa el gate por activo, y no sobrevive a la corrección entre 15 activos
(se esperaban 1,5 falsos positivos por azar). Por eso las señales siguen como **SOLO INFORMATIVAS**.
Bajar el listón para que "pasen" sería engañarnos.

## Qué se añadió

| Familia | Idea | Referencia | Combinaciones |
|---|---|---|---|
| `tsmom` | Largo si el retorno de los últimos 63/126/252 días es positivo | Moskowitz, Ooi y Pedersen (2012) | 3 |
| `trend_ensemble` | Exposición = fracción de 6 votos de tendencia (3 medias, 3 momentum) | Hurst, Ooi y Pedersen (2017) | 1 |
| `vol_managed_trend` / `vol_managed_hold` | Exposición × min(1, vol típica / vol actual) | Moreira y Muir (2017); Harvey et al. (2018) | 2 + 1 |
| `regime_trend` | Tendencia, fuera si la vol de 21 días está en su cola alta de 3 años | — | 4 |
| `cross_asset_riskoff` | Tendencia propia, fuera si BTC (cripto) o SPY (acciones) está bajo su media | — | 2 |
| `ml_logistic` | Logística L2 sobre 11 rasgos causales, reentreno cada 63 velas | — | 2 |
| `ml_gbm` | Gradient boosting muy regularizado (extra opcional `[ml]`) | — | 2 |
| `hmm_regime` | HMM gaussiano, **solo filtrado hacia delante**, exposición = P(régimen alcista) | Hamilton (1989) | 2 |
| `bayes_trend` | Deriva Normal-Inversa-Gamma con prior escéptico; exposición = P(deriva > 0) | — | 1 |

Total registrado: 44 combinaciones en 13 familias (24 del PR 3 + 20 nuevas). Todas son causales (tests que
perturban el futuro y exigen el mismo pasado). La exposición es largo/plano 0–100 % en pasos de 25 %.

**ML sin fugas:** etiqueta = subida a `h` velas (5 o 21). Un ajuste en la vela `T` solo usa filas con
`i + h + 5 ≤ T` (purga del horizonte + embargo de 5), ventana móvil de 1000 filas y estandarización con
estadísticos de esa ventana. El HMM nunca usa suavizado ni Viterbi sobre el futuro. Con ~1000×11 filas por
ajuste la GPU no aporta: todo corre en CPU (GBM ~3,5 s por activo de 8000 velas).

## Cómo se controla el sobreajuste

1. **Walk-forward** (train 1000 / test 126) + **holdout final del 15 %**, igual que en el PR 3.
2. **Sharpe deflactado (DSR) ≥ 0,90 como requisito nuevo** (antes solo se mostraba). Cuenta como prueba
   **cada estrategia registrada**, aunque no esté en el universo de selección, medida en el mismo tramo
   OOS (sin calentamiento ni holdout). N efectivo = participation ratio de la matriz de correlación, con
   mínimo = familias + 3 procedimientos de selección comparados (aquí 13 + 3 = 16).
3. **Entre activos:** Benjamini-Hochberg (FDR 10 %) sobre p = 1 − DSR.
4. La curva OOS se reconstruye con las posiciones encadenadas: el cambio de estrategia entre folds paga
   su coste real.
5. Dos revisiones independientes con subagentes (no anclados en mis conclusiones) buscaron fugas, errores
   estadísticos y de contabilidad; todos los hallazgos se corrigieron.

**Decisión tomada después de ver datos (lo declaro):** el universo de la señal en vivo es `robust`
porque en la comparación seleccionar entre muchas variantes (`all`) daba peor resultado fuera de muestra
que seleccionar entre pocas familias suaves. Esa elección se penaliza como 3 pruebas extra en el DSR, y
el holdout ya se ha visto: **la única prueba realmente intacta que queda es el paper trading hacia
delante**.

## Resultados con toda la historia (universo en vivo `robust`)

Sharpe y caída máxima fuera de muestra (walk-forward, costes 15 pb por unidad de rotación).

| Activo | Sharpe estrategia | Sharpe B&H | PSR | DSR | Caída máx. | Caída máx. B&H | ¿Validada? |
|---|---|---|---|---|---|---|---|
| SPY | 0,59 | 0,55 | 1,00 | 0,87 | −21 % | −55 % | no (DSR) |
| QQQ | 0,59 | 0,74 | 1,00 | 0,77 | −30 % | −53 % | no (DSR) |
| MSFT | 0,83 | 0,80 | 1,00 | 0,97 | −48 % | −69 % | **sí** |
| AAPL | 0,61 | 0,66 | 1,00 | 0,70 | −79 % | −82 % | no |
| TSLA | 0,51 | 0,80 | 0,94 | 0,54 | −76 % | −74 % | no |
| BTC | 0,90 | 0,86 | 0,99 | 0,54 | −52 % | −77 % | no |
| ETH | 1,01 | 0,94 | 1,00 | 0,88 | −45 % | −79 % | no (DSR) |
| IWM / EFA / EEM / TLT / IEF / GLD / SOL / LTC | ≤ 0,48 | — | ≤ 0,98 | ≤ 0,42 | — | — | no |

Comparación de universos (mismo gate): `robust` mejora a `timing` (PR 3) en SPY, QQQ, IWM, TSLA, BTC, ETH
y MSFT; `ml` solo mejora a `robust` en TSLA (Sharpe 0,62, DSR 0,68) y GLD (0,21), ambas sin validar, y queda
muy por debajo en BTC, LTC y EEM. **Los modelos de ML no aportan ventaja demostrable con datos diarios.**

Con solo 2500 velas (lo que usaba `senales` antes) ningún activo valida: hay poca historia fuera de
muestra para distinguir un Sharpe de 0,6 del azar. Por eso `senales` descarga ahora 8000 velas por defecto.

## Riesgo de cola (bootstrap y MCMC)

Cada señal incluye la sección `risk`:

- **Bootstrap estacionario** (Politis-Romano, bloque automático Politis-White sobre retornos y |retornos|):
  intervalos 5/50/95 % de Sharpe, CAGR y caída máxima de la estrategia OOS; VaR/CVaR 95/99 % a 1 y 10 días
  (10 días por ventanas compuestas de las trayectorias remuestreadas, no por raíz del tiempo).
- **MCMC**: Student-t bayesiano sobre retornos estandarizados por volatilidad EWMA; Metropolis adaptativo
  con 4 cadenas, R-hat y ESS. Da VaR/CVaR predictivo escalado por la volatilidad actual con intervalos
  creíbles del 90 %.
- **Tamaño:** se usa el CVaR 99 % a 1 día más conservador entre bootstrap y MCMC (p95 posterior), y la
  posición no puede perder en esperanza más del 0,5 % del capital en el peor 1 % de los días
  (`risk.max_position_cvar_fraction`). El Risk Engine aplica el mismo límite (`MAX_POSITION_CVAR_EXCEEDED`)
  cuando recibe la estimación; nunca bloquea ventas.

## Limitaciones honestas

- Hiperparámetros fijos de los modelos (ventana, penalización, escalas) no se cuentan como pruebas: el N
  efectivo infravalora algo lo explorado.
- Activos y periodo elegidos por el investigador; sesgo de supervivencia en acciones individuales (AAPL,
  MSFT, TSLA son ganadoras conocidas).
- Costes fijos de 15 pb; en exchanges minoristas la comisión real puede ser mayor.
- VaR/CVaR son estimaciones, no garantías. El bootstrap supone estacionariedad por bloques.
- Rentabilidad pasada no garantiza rentabilidad futura.

## Próximo paso recomendado

Ejecutar `financia2 senales` a diario en paper durante 3–6 meses y comparar las señales con lo ocurrido.
Esa es la única evidencia que no hemos mirado todavía. Si una estrategia validada sigue funcionando en
paper, se puede plantear (con revisión aparte y autorización explícita) pasar a testnet.
