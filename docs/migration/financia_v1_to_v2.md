# Migración FinancIA → FinancIA2

## Capacidades a preservar

| FinancIA actual | Destino FinancIA2 | Tratamiento |
|---|---|---|
| CCXT: ticker/OHLCV/order book | `data/providers/ccxt_provider.py` | Adaptar a Polars y separar lectura de ejecución. |
| Yahoo Finance: acciones/ETFs | `data/providers/yahoo_provider.py` | Adaptar a esquema canónico y política de ajustes. |
| Análisis RSI/MACD/EMA/ATR | `quant/features.py` y módulos de señales | Reimplementar con Polars; validar fórmulas. |
| Predictor Gradient Boosting | `quant/models/` (fase posterior) | Corregir leakage; target de retorno/horizonte explícito; walk-forward. |
| Sentimiento, noticias y Fear & Greed | `data/connectors/news`, RAG y Research Agent | Preservar fuentes, fechas y procedencia; contenido externo es no confiable. |
| Histórico SQLite `data/historical_db.py` | Medallion Parquet + DuckDB | Exportar SQLite a Parquet por lotes; reconciliar conteos/hashes antes de retirar SQLite. |
| Paper trading en memoria | `execution/paper_broker.py` | Sustituir por ledger persistente DuckDB y risk checks. |
| Agente Anthropic monolítico | ModelRouter + LangGraph | Desacoplar proveedor; mantener Anthropic como opción, no como hard dependency. |
| Streamlit + Next.js/Supabase | `app/dashboard` | No borrar. Migrar backend por API/adaptadores; revisar si Supabase deja de ser necesario para despliegue. |
| Supabase sync | Pipeline de exportación explícito (opcional) | No mantenerlo como almacenamiento central local si la decisión es DuckDB-only. |

## Defectos que requieren tratamiento explícito

1. El paper trading anterior mantenía portfolio/orders en variables globales y se perdía al reiniciar.
2. La función de paper order no comprobaba cantidad positiva y podía aceptar cantidades inválidas.
3. Existía `place_real_order` directo en el conector; no debe migrarse como ruta habilitada.
4. El predictor anterior ajustaba `MinMaxScaler` antes de la separación temporal; el scaler debe ajustarse solo con train.
5. Se generaban predicciones multi-step pero el tracking se expresaba en días calendario; migrar a `horizon_bars`, `timeframe`, `target_timestamp` y calendario.
6. El bucle de agente era un `while True` sin límite de iteraciones; LangGraph debe tener límites, timeouts y estado.
7. El contenido externo de noticias/Reddit debe separarse de las instrucciones del sistema para prevenir prompt injection.

## Procedimiento de migración de datos

1. Congelar una copia de seguridad de la SQLite original.
2. Exportar lotes OHLCV a Parquet preservando `asset_class`, `symbol`, `timeframe`, `ts`, `source`.
3. Escribir manifiesto por partición: filas, min/max timestamp, checksum, proveedor y fecha de exportación.
4. Comparar conteos, duplicados, rangos y agregados básicos con SQLite.
5. Importar predictions/KPIs a tablas DuckDB, conservando IDs o una clave de origen `legacy_id`.
6. Correr shadow queries contra SQLite y DuckDB antes de cambiar lecturas.
7. No borrar la base vieja hasta cerrar la reconciliación y verificar backup restaurable.
