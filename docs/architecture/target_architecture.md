# Arquitectura objetivo de FinancIA2

## 1. Visión

FinancIA2 se diseña como una plataforma cuantitativa local-first y multi-asset (cripto, acciones y ETFs), con capacidad híbrida de inferencia local/API. El centro del sistema es el plano de datos, no el LLM.

## 2. Capas

### Ingestion

Conectores aislados para CCXT, Yahoo Finance y proveedores de noticias/fundamentales. Cada conector expone contratos canónicos y devuelve payloads con `source`, `event_timestamp`, `ingestion_timestamp`, `symbol`, `venue` y `timeframe`. Las respuestas originales se preservan en Bronze.

### Medallion

- Bronze: payload crudo NDJSON/JSON y archivos originales versionados.
- Silver: OHLCV armonizado en Parquet, UTC, deduplicado e identificado por proveedor.
- Gold: features, factores, predicciones, métricas y señales con lineage.

Polars ejecuta transformaciones; DuckDB consulta archivos Parquet y mantiene el catálogo. Evitar duplicar OHLCV dentro de tablas DuckDB.

### DuckDB

Esquemas lógicos: `meta`, `market`, `quant`, `trading`, `risk`, `rag`, `agents`, `observability`. El servicio writer serializa escrituras; DuckDB se mantiene embebido en el proceso de aplicación. Los agentes no reciben conexiones de escritura independientes.

### Quant research

VectorBT explora estrategias vectorizadas. LEAN valida candidatos mediante eventos, fills y modelos de ejecución. Qlib, Kronos y FinRL son integraciones opcionales posteriores. Los motores consumen el mismo contrato de datos y un identificador/versión de dataset.

### Multiagente

LangGraph coordina Market, Quant, Forecast, Research, Portfolio y Evaluator. El agente genera análisis e hipótesis; no controla los permisos ni ejecuta por sí mismo.

### Risk & execution

Risk Engine determinista y aislado. Paper Broker conserva balances y órdenes en DuckDB. No existe ejecución real habilitada en este bootstrap.

## 3. Vector DB y RAG

DuckDB almacena documentos, chunks, embeddings, modelo/versión, dimensiones, hash y metadatos. El primer retrieval es cosine similarity exacta en Python/Numpy sobre candidatos filtrados en DuckDB. Después se puede evaluar `vss`/HNSW, pero debe compararse contra la búsqueda exacta (recall@k) y poder reconstruirse desde las filas persistidas. FTS/BM25 se incorpora como segunda modalidad para búsqueda híbrida.

No embeddings OHLCV masivos: los datos numéricos se consultan con SQL/Polars. RAG se reserva para noticias, filings, research, hipótesis y documentación.

## 4. Memoria y concurrencia

- Working memory: estado serializable por ejecución.
- Episodic memory: ejecuciones, decisiones y resultados.
- Semantic memory: fragmentos indexados en `rag`.
- Procedural memory: reglas en `CLAUDE.md`, skills y docs versionados.

DuckDB se usa como DB local single-writer coordinada. Si en el futuro se exige multi-writer distribuido o servicio multiusuario, revisar el requerimiento antes de introducir otro motor.

## 5. Presupuesto hardware

Perfil base i7-11800H / 16 GB RAM / RTX 3060 Laptop 6 GB:
- DuckDB 3 GB y 4 hilos.
- Polars 4 hilos iniciales.
- 1 backtest pesado simultáneo.
- 1 inferencia GPU simultánea; contexto 4096 inicial.
- No cargar de forma simultánea LLM local, Kronos, FinRL y embeddings Transformer.
- Datos persistentes en SSD, pero mantener el Lake fuera de Git y controlar espacio libre.
