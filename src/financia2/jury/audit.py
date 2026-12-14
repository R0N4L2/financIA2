"""Auditoría del jurado: cada veredicto y cada voto quedan en DuckDB y en NDJSON (solo se añade).

- DuckDB ``agents.jury_verdicts`` (1 fila por señal) y ``agents.jury_votes`` (1 fila por jurado).
- NDJSON diario en ``<runtime>/audit/jurado/fecha=AAAA-MM-DD.ndjson``: copia legible e independiente
  de la base de datos, útil si DuckDB se restaura desde una copia de seguridad.
"""
from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from financia2.storage.duckdb_store import DuckDBStore


def audit_dir(store: DuckDBStore) -> Path:
    return store.path.parent / "audit" / "jurado"


def persist_jury(report: Mapping[str, Any], signal_id: str, store: DuckDBStore,
                 *, ndjson_dir: Path | None = None) -> str | None:
    """Guarda el veredicto y los votos de ``report['jury']``. Devuelve el id del veredicto (o None)."""
    jury = report.get("jury")
    if not isinstance(jury, Mapping):
        return None
    verdict_id = str(uuid.uuid4())
    votes = [v for v in jury.get("votes") or [] if isinstance(v, Mapping)]
    context = jury.get("context") or {}
    with store.transaction() as conn:
        conn.execute(
            """INSERT INTO agents.jury_verdicts (verdict_id, signal_id, symbol, timeframe, bar_timestamp, action,
                   backend, verdict, score, voters, multiplier, fraction_before, fraction_after, veto_by,
                   context_tokens, jury_json)
               VALUES (?, ?, ?, ?, CAST(? AS TIMESTAMPTZ), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [verdict_id, signal_id, report.get("symbol"), report.get("timeframe"), report.get("bar_timestamp"),
             report.get("action"), jury.get("backend"), jury.get("verdict"), jury.get("score"),
             jury.get("voters"), jury.get("multiplier"), jury.get("fraction_before_jury"),
             jury.get("fraction_after_jury"), jury.get("veto_by"), context.get("total_tokens"),
             json.dumps(jury, ensure_ascii=False, default=str)],
        )
        for vote in votes:
            conn.execute(
                """INSERT INTO agents.jury_votes (vote_id, verdict_id, juror, backend, stance, confidence, weight,
                       veto_right, rationale, evidence_json, context_tokens, context_chars, latency_ms, outcome,
                       error)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [str(uuid.uuid4()), verdict_id, vote.get("juror"), vote.get("backend"), vote.get("stance"),
                 vote.get("confidence"), vote.get("weight"), bool(vote.get("veto_right")), vote.get("rationale"),
                 json.dumps(vote.get("evidence") or {}, ensure_ascii=False, default=str),
                 vote.get("context_tokens"), vote.get("context_chars"), vote.get("latency_ms"),
                 vote.get("outcome"), vote.get("error")],
            )
    folder = ndjson_dir or audit_dir(store)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC)
    record = {"event": "jury_verdict", "verdict_id": verdict_id, "signal_id": signal_id,
              "symbol": report.get("symbol"), "timeframe": report.get("timeframe"),
              "bar_timestamp": report.get("bar_timestamp"), "action": report.get("action"),
              "recorded_at_utc": stamp.isoformat(), "jury": jury}
    with (folder / f"fecha={stamp:%Y-%m-%d}.ndjson").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    return verdict_id
