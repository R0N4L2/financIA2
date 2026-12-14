"""Read-only data access for the local dashboard.

Everything returned is plain JSON (str/float/int/bool/None, lists, dicts): ``json.dumps`` works
without ``default=``. Non-finite floats are converted to ``None``. This module never writes.
"""
from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime
from typing import Any

from financia2.storage.duckdb_store import DuckDBStore

ORDERS_LIMIT = 50

_LATEST_SIGNALS_SQL = """
    SELECT report_json, created_at
    FROM quant.signals
    QUALIFY row_number() OVER (PARTITION BY symbol, timeframe ORDER BY created_at DESC, bar_timestamp DESC) = 1
"""

_HISTORY_SQL = """
    SELECT symbol, timeframe, bar_timestamp, action, direction,
           COALESCE(json_extract_string(report_json, '$.status'),
                    CASE WHEN validated THEN 'VALIDADA' ELSE 'SOLO INFORMATIVA' END) AS status,
           strategy, created_at
    FROM quant.signals
    ORDER BY created_at DESC, bar_timestamp DESC
    LIMIT ?
"""

_ORDERS_SQL = """
    SELECT created_at, symbol, side, quantity, fill_price, notional, fee, status
    FROM trading.paper_orders
    WHERE account_id = ?
    ORDER BY created_at DESC
    LIMIT ?
"""

_BALANCES_SQL = "SELECT asset, quantity FROM trading.paper_balances WHERE account_id = ? ORDER BY asset"


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _jsonable(value: Any) -> Any:
    """Recursively coerce to strict-JSON types (NaN/inf -> None, datetimes -> ISO)."""
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (datetime, date)):
        return _iso(value)
    try:  # numpy / Decimal scalars
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return number if math.isfinite(number) else None


def _parse_report(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _rows(store: DuckDBStore, sql: str, params: list[Any]) -> list[dict[str, Any]]:
    names, rows = store.columns(sql, params)
    return [dict(zip(names, row, strict=True)) for row in rows]


def load_dashboard_data(
    store: DuckDBStore, *, history_limit: int = 50, account_id: str = "primary-paper",
) -> dict[str, Any]:
    signals: list[dict[str, Any]] = []
    for row in _rows(store, _LATEST_SIGNALS_SQL, []):
        report = _parse_report(row["report_json"])
        report["created_at"] = _iso(row["created_at"])
        signals.append(report)
    signals.sort(key=lambda r: (r.get("status") != "VALIDADA", str(r.get("symbol", "")),
                                str(r.get("timeframe", ""))))

    balances = {str(r["asset"]): r["quantity"] for r in _rows(store, _BALANCES_SQL, [account_id])}
    orders = [
        {**row, "created_at": _iso(row["created_at"])}
        for row in _rows(store, _ORDERS_SQL, [account_id, ORDERS_LIMIT])
    ]
    history = [
        {**row, "bar_timestamp": _iso(row["bar_timestamp"]), "created_at": _iso(row["created_at"])}
        for row in _rows(store, _HISTORY_SQL, [max(0, int(history_limit))])
    ]
    return _jsonable({
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "mode": "paper",
        "signals": signals,
        "portfolio": {"account_id": account_id, "balances": balances, "orders": orders},
        "history": history,
    })
