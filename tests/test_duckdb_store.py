import pytest

duckdb = pytest.importorskip("duckdb")
from financia2.storage.duckdb_store import DuckDBStore


def test_store_initializes_schemas(tmp_path):
    store = DuckDBStore(tmp_path / "test.duckdb", memory_limit="512MB", threads=1)
    schemas = {row[0] for row in store.fetchall("SELECT schema_name FROM information_schema.schemata")}
    assert {"meta", "market", "quant", "trading", "rag", "agents"}.issubset(schemas)
    store.close()
