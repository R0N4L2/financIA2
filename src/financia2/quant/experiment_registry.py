from __future__ import annotations

import json
import uuid
from typing import Any

from financia2.storage.duckdb_store import DuckDBStore


class ExperimentRegistry:
    def __init__(self, store: DuckDBStore):
        self.store = store

    def register(
        self, name: str, config: dict[str, Any], *, strategy_id: str | None = None,
        dataset_version: str | None = None, code_hash: str | None = None,
    ) -> str:
        experiment_id = str(uuid.uuid4())
        self.store.execute(
            """INSERT INTO quant.experiments
               (experiment_id, name, status, strategy_id, dataset_version, config_json, code_hash)
               VALUES (?, ?, 'CREATED', ?, ?, ?, ?)""",
            [experiment_id, name, strategy_id, dataset_version, json.dumps(config), code_hash],
        )
        return experiment_id

    def finish(self, experiment_id: str, metrics: dict[str, Any], status: str = "COMPLETED") -> None:
        allowed = {"COMPLETED", "FAILED", "REJECTED"}
        if status not in allowed:
            raise ValueError(f"Invalid terminal status: {status}")
        self.store.execute(
            "UPDATE quant.experiments SET status=?, metrics_json=? WHERE experiment_id=?",
            [status, json.dumps(metrics), experiment_id],
        )
