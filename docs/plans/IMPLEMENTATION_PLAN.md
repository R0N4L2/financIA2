# FinancIA2 — Implementation Plan

## Current status

- [x] Claude Code installation skill, recovery skill, beginner guide and reusable prompts.
- [x] Windows PowerShell bootstrap installer (requires execution validation on Windows).
- [x] Authorization matrix and no-technical-knowledge operating protocol.
- [x] Hardware profile tiers and adaptive resource policy documented.

- [x] Repository and selected legacy modules inspected.
- [x] Target architecture and local hardware profile documented.
- [x] DuckDB schemas and serialized store bootstrap.
- [x] Medallion Lake primitives.
- [x] Initial CCXT/Yahoo/news adapters.
- [x] Risk Engine and persistent paper broker baseline.
- [x] DuckDB embedding store with exact cosine search.
- [x] Temporal validation and leakage-safe GradientBoosting baseline.
- [ ] Run full tests after installing DuckDB/Polars and optional extras.
- [ ] Migrate and reconcile full legacy history.
- [ ] Port all existing news/sentiment/KPI workflows.
- [ ] Reconnect and preserve Streamlit/Next.js dashboards.
- [ ] Integrate VectorBT, LEAN, Qlib and Kronos with shared dataset contracts.
- [ ] Implement LangGraph production nodes and checkpoint adapter.

## Next engineering order

1. Run autonomous setup through Claude Code using `.claude/skills/financia2-install`; validate the PowerShell installer on Windows.
2. Install base dependencies, run `financia2 init-db`, `financia2 doctor`, and pytest.
3. Verify DuckDB schema and Polars contracts on local Windows machine.
4. Import one small OHLCV sample from CCXT and one ticker from Yahoo; write Bronze/Silver and inspect Parquet with DuckDB.
5. Migrate the old SQLite OHLCV data with a backup, manifests and reconciliation; do not delete source DB.
6. Add marking-to-market portfolio service before using the paper broker beyond unit tests.
7. Integrate VectorBT; keep LEAN as later event-driven validation.
8. Add RAG ingestion/chunking/embedding pipeline and test retrieval quality.
9. Add LangGraph agent nodes with read-only data tools; wire risk and paper as separate controlled services.
