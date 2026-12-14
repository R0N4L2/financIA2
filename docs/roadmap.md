# Roadmap de implementación

## P-1 — Instalación autónoma para usuarios no técnicos
- Claude Code como instalador, configurador, operador y mantenedor técnico.
- Detección de SO, Python, CPU, RAM, GPU/VRAM, disco y conectividad.
- Clasificación automática de hardware y límites adaptativos.
- Instalación idempotente en entorno Python aislado.
- Autorizaciones granulares; ningún bypass de permisos.
- Diagnóstico, reparación, smoke tests e informe legible.
- Windows como primer sistema operativo soportado; adaptación segura para equipos equivalentes o superiores.

Criterio de aceptación: un usuario sin conocimientos técnicos solo pide instalar y responde a autorizaciones explicadas; Claude Code realiza la parte técnica y reporta pruebas verificables.

## P0 — Bootstrap y controles
- Configuración por YAML/env y perfil de hardware.
- DuckDB schema y writer serializado.
- Data Lake Bronze/Silver/Gold.
- Contratos y data quality OHLCV.
- Risk Engine con pruebas adversariales.
- Paper ledger persistente.

## P1 — Migración de capacidades
- Portar conectores CCXT/Yahoo.
- Portar noticias, sentimiento y KPIs por adaptadores.
- Exportar el histórico SQLite a Parquet/DuckDB con reconciliación.
- Portar el dashboard sin reescribir interfaz antes de tener contratos backend estables.

## P2 — Quant research
- Feature store Gold.
- Benchmark naïve y modelos clásicos.
- Chronological split y walk-forward.
- Experiment Registry y reportes reproducibles.
- VectorBT.

## P3 — Backtest event-driven
- Adaptador LEAN.
- Reglas idénticas de estrategia y datasets.
- Cost model, slippage, spread, fills y restricciones.
- Evaluador independiente y criterios de promoción.

## P4 — ML/forecasting
- LightGBM/XGBoost baselines.
- Kronos mini como benchmark experimental, no señal única.
- Qlib como research aislado.
- Model registry y drift monitoring.

## P5 — RAG y agentes
- Ingesta de documentos, chunking y embeddings versionados.
- DuckDB vector exact retrieval + FTS/BM25; comparar contra HNSW si procede.
- LangGraph supervisor y agentes con herramientas de mínimos privilegios.
- Checkpoint adapter persistido en DuckDB.

## P6 — Paper / testnet gate
- Mark-to-market de portafolio, reconciliación y ledger.
- Simulación de costes y liquidez.
- Testnet aislado si existe una necesidad concreta.
- Real trading permanece fuera del alcance hasta una revisión formal independiente.

Cada fase requiere tests, evidencia de ejecución y revisión de seguridad antes de promoverse.
