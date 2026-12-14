---
name: data-quality
description: Validar datos OHLCV, contratos de esquema, linaje y capas Medallion Bronze/Silver/Gold.
---

# Data Quality

- Polars como motor de transformación; preferir LazyFrame.
- Validar OHLCV: positivos, high/low coherentes, volumen no negativo, timestamps únicos y ordenados.
- Mantener timestamp de evento y de ingestión; almacenar UTC.
- Registrar fuente, venue, símbolo, timeframe y versión de esquema.
- Bronze es inmutable; Silver normalizado; Gold derivado y versionado.
- No inventar precios ni interpolar silenciosamente.
- Consultar Parquet con DuckDB/Polars; evitar duplicar datasets completos en DuckDB.
- Crear manifiestos de partición y comprobar conteos/hashes.
