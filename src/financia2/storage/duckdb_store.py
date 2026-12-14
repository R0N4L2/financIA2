from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import duckdb


class DuckDBStore:
    """Single-process DuckDB facade. All writes are serialized through one connection.

    Do not share the underlying DuckDB connection with agents or worker processes.
    For this local desktop profile, workers send write requests to the application process.
    """

    def __init__(self, database_path: str | Path, memory_limit: str = "3GB", threads: int = 4):
        self.path = Path(database_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.parent.joinpath("tmp").mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = duckdb.connect(str(self.path))
        self._conn.execute(f"SET memory_limit = '{memory_limit}'")
        self._conn.execute(f"SET threads = {int(threads)}")
        temp_directory = (self.path.parent / "tmp").as_posix().replace("'", "''")
        self._conn.execute(f"SET temp_directory = '{temp_directory}'")
        self.initialize()

    def initialize(self) -> None:
        statements = [
            "CREATE SCHEMA IF NOT EXISTS meta",
            "CREATE SCHEMA IF NOT EXISTS market",
            "CREATE SCHEMA IF NOT EXISTS quant",
            "CREATE SCHEMA IF NOT EXISTS trading",
            "CREATE SCHEMA IF NOT EXISTS risk",
            "CREATE SCHEMA IF NOT EXISTS rag",
            "CREATE SCHEMA IF NOT EXISTS agents",
            "CREATE SCHEMA IF NOT EXISTS observability",
            """CREATE TABLE IF NOT EXISTS meta.schema_migrations (
                version VARCHAR PRIMARY KEY, applied_at TIMESTAMPTZ DEFAULT current_timestamp)""",
            """CREATE TABLE IF NOT EXISTS market.instruments (
                instrument_id VARCHAR PRIMARY KEY, symbol VARCHAR NOT NULL,
                asset_class VARCHAR NOT NULL, venue VARCHAR, base_currency VARCHAR,
                quote_currency VARCHAR, metadata_json JSON, updated_at TIMESTAMPTZ DEFAULT current_timestamp)""",
            """CREATE TABLE IF NOT EXISTS quant.experiments (
                experiment_id VARCHAR PRIMARY KEY, name VARCHAR NOT NULL, status VARCHAR NOT NULL,
                strategy_id VARCHAR, dataset_version VARCHAR, config_json JSON NOT NULL,
                metrics_json JSON, code_hash VARCHAR, created_at TIMESTAMPTZ DEFAULT current_timestamp)""",
            """CREATE TABLE IF NOT EXISTS quant.strategies (
                strategy_id VARCHAR NOT NULL, version VARCHAR NOT NULL, name VARCHAR NOT NULL,
                status VARCHAR NOT NULL, spec_json JSON NOT NULL, created_at TIMESTAMPTZ DEFAULT current_timestamp,
                PRIMARY KEY(strategy_id, version))""",
            """CREATE TABLE IF NOT EXISTS quant.signals (
                signal_id VARCHAR PRIMARY KEY, experiment_id VARCHAR, symbol VARCHAR NOT NULL,
                asset_class VARCHAR NOT NULL, timeframe VARCHAR NOT NULL, bar_timestamp TIMESTAMPTZ NOT NULL,
                action VARCHAR NOT NULL, direction VARCHAR NOT NULL, strategy VARCHAR NOT NULL,
                validated BOOLEAN NOT NULL, close DOUBLE, stop_price DOUBLE, suggested_fraction DOUBLE,
                report_json JSON NOT NULL, created_at TIMESTAMPTZ DEFAULT current_timestamp)""",
            """CREATE TABLE IF NOT EXISTS trading.paper_balances (
                account_id VARCHAR NOT NULL, asset VARCHAR NOT NULL, quantity DOUBLE NOT NULL,
                updated_at TIMESTAMPTZ DEFAULT current_timestamp, PRIMARY KEY(account_id, asset))""",
            """CREATE TABLE IF NOT EXISTS trading.paper_orders (
                order_id VARCHAR PRIMARY KEY, account_id VARCHAR NOT NULL, symbol VARCHAR NOT NULL,
                side VARCHAR NOT NULL, quantity DOUBLE NOT NULL, requested_price DOUBLE NOT NULL,
                fill_price DOUBLE NOT NULL, notional DOUBLE NOT NULL, fee DOUBLE NOT NULL,
                status VARCHAR NOT NULL, risk_decision_json JSON NOT NULL,
                created_at TIMESTAMPTZ DEFAULT current_timestamp)""",
            """CREATE TABLE IF NOT EXISTS rag.documents (
                document_id VARCHAR PRIMARY KEY, source VARCHAR, source_uri VARCHAR,
                document_type VARCHAR, published_at TIMESTAMPTZ, ingested_at TIMESTAMPTZ DEFAULT current_timestamp,
                content_hash VARCHAR, metadata_json JSON)""",
            """CREATE TABLE IF NOT EXISTS rag.chunks (
                chunk_id VARCHAR PRIMARY KEY, document_id VARCHAR NOT NULL, chunk_index INTEGER NOT NULL,
                text VARCHAR NOT NULL, embedding_model VARCHAR NOT NULL, embedding_version VARCHAR NOT NULL,
                dimensions INTEGER NOT NULL, embedding FLOAT[] NOT NULL, metadata_json JSON,
                created_at TIMESTAMPTZ DEFAULT current_timestamp)""",
            """CREATE TABLE IF NOT EXISTS agents.memory (
                memory_id VARCHAR PRIMARY KEY, memory_type VARCHAR NOT NULL, agent_name VARCHAR,
                content VARCHAR NOT NULL, metadata_json JSON, created_at TIMESTAMPTZ DEFAULT current_timestamp)""",
            """CREATE TABLE IF NOT EXISTS agents.jury_verdicts (
                verdict_id VARCHAR PRIMARY KEY, signal_id VARCHAR NOT NULL, symbol VARCHAR, timeframe VARCHAR,
                bar_timestamp TIMESTAMPTZ, action VARCHAR, backend VARCHAR NOT NULL, verdict VARCHAR NOT NULL,
                score DOUBLE, voters INTEGER, multiplier DOUBLE, fraction_before DOUBLE, fraction_after DOUBLE,
                veto_by VARCHAR, context_tokens INTEGER, jury_json JSON NOT NULL,
                created_at TIMESTAMPTZ DEFAULT current_timestamp)""",
            """CREATE TABLE IF NOT EXISTS agents.jury_votes (
                vote_id VARCHAR PRIMARY KEY, verdict_id VARCHAR NOT NULL, juror VARCHAR NOT NULL, backend VARCHAR,
                stance VARCHAR NOT NULL, confidence DOUBLE, weight DOUBLE, veto_right BOOLEAN, rationale VARCHAR,
                evidence_json JSON, context_tokens INTEGER, context_chars INTEGER, latency_ms DOUBLE,
                outcome VARCHAR, error VARCHAR, created_at TIMESTAMPTZ DEFAULT current_timestamp)""",
            """CREATE TABLE IF NOT EXISTS observability.events (
                event_id VARCHAR PRIMARY KEY, correlation_id VARCHAR, event_type VARCHAR NOT NULL,
                component VARCHAR, payload_json JSON, created_at TIMESTAMPTZ DEFAULT current_timestamp)""",
        ]
        with self._lock:
            for statement in statements:
                self._conn.execute(statement)
            self._conn.execute("INSERT OR IGNORE INTO meta.schema_migrations(version) VALUES ('0001_initial')")
            self._conn.execute("INSERT OR IGNORE INTO meta.schema_migrations(version) VALUES ('0002_signals')")
            self._conn.execute("INSERT OR IGNORE INTO meta.schema_migrations(version) VALUES ('0003_jury')")

    @contextmanager
    def transaction(self) -> Iterator[duckdb.DuckDBPyConnection]:
        with self._lock:
            self._conn.execute("BEGIN TRANSACTION")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def execute(self, sql: str, parameters: list[Any] | tuple[Any, ...] | None = None) -> None:
        with self._lock:
            self._conn.execute(sql, parameters or [])

    def fetchall(self, sql: str, parameters: list[Any] | tuple[Any, ...] | None = None) -> list[tuple]:
        with self._lock:
            return self._conn.execute(sql, parameters or []).fetchall()

    def fetchone(self, sql: str, parameters: list[Any] | tuple[Any, ...] | None = None) -> tuple | None:
        with self._lock:
            return self._conn.execute(sql, parameters or []).fetchone()

    def columns(self, sql: str, parameters: list[Any] | tuple[Any, ...] | None = None) -> tuple[list[str], list[tuple]]:
        with self._lock:
            result = self._conn.execute(sql, parameters or [])
            names = [item[0] for item in result.description]
            return names, result.fetchall()

    def close(self) -> None:
        with self._lock:
            self._conn.close()
