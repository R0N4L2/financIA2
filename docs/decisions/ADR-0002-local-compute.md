# ADR-0002 — Presupuesto de cómputo local

- Estado: aceptada para el equipo declarado.
- Hardware: i7-11800H, 16 GB RAM, RTX 3060 Laptop 6 GB VRAM.
- Decisión inicial: DuckDB 3 GB / 4 threads, Polars 4 threads, un backtest y una inferencia GPU simultáneos, contexto LLM 4096.
- No se instalarán por defecto Qlib, FinRL, transformers pesados ni modelos de gran tamaño.
- Los perfiles se revisan con mediciones reales de RAM, VRAM, temperatura, latencia y disco.
