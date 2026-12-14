# ADR-0001 — Plataforma unificada de datos local

- Estado: aceptada para el bootstrap.
- Decisión: Polars + Parquet + JSON/NDJSON + DuckDB.
- Motivo: procesamiento columnar eficiente, archivos analíticos abiertos, formato de eventos legible y motor SQL embebido con extensiones analíticas/vectoriales.
- Consecuencias: DuckDB tiene que operar bajo un patrón de escritura coordinada en un desktop local; Parquet es la fuente de verdad para datos voluminosos; RAG vectorial debe ser reconstruible.
- No incluido: despliegue multiusuario con escrituras concurrentes distribuidas. Si eso se vuelve requisito, crear una ADR nueva antes de agregar otra base de datos.
