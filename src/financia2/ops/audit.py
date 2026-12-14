"""Bitácora de operaciones (``logs/trades.jsonl``) y alertas opcionales.

Cada línea es un JSON con ``prev`` (hash de la línea anterior) y ``hash`` (SHA-256 de la línea
sin ese campo): si alguien edita o borra una línea intermedia, :func:`verify` lo detecta.
Las alertas (Telegram vía Apprise si está instalado, o la API HTTP de Telegram) son opcionales,
llevan solo un resumen sin claves y nunca bloquean una operación si fallan.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from financia2.ops.output import dumps

GENESIS = "0" * 64
MAX_RECORD_CHARS = 4000


def _hash(record: Mapping[str, Any]) -> str:
    return hashlib.sha256(dumps({k: v for k, v in record.items() if k != "hash"}).encode("utf-8")).hexdigest()


def _last_hash(path: Path) -> str:
    if not path.exists() or path.stat().st_size == 0:
        return GENESIS
    with path.open("rb") as handle:  # lee solo el final del archivo
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        handle.seek(max(0, size - 16_384))
        tail = handle.read().decode("utf-8", errors="replace").strip().splitlines()
    if not tail:
        return GENESIS
    import json

    try:
        return str(json.loads(tail[-1]).get("hash") or GENESIS)
    except ValueError:
        return "CORRUPT"


def append(path: str | Path, event: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Añade un evento a la bitácora y devuelve el registro guardado."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {"ts": datetime.now(UTC).isoformat(timespec="milliseconds"), "event": event,
                              **dict(payload)}
    if len(dumps(record)) > MAX_RECORD_CHARS:
        record = {"ts": record["ts"], "event": event, "truncated": True,
                  "summary": dumps(dict(payload))[: MAX_RECORD_CHARS - 200]}
    record["prev"] = _last_hash(path)
    record["hash"] = _hash(record)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(dumps(record) + "\n")
    return record


def verify(path: str | Path) -> dict[str, Any]:
    """Comprueba la cadena de hashes. Devuelve ``{"ok", "lines", "first_bad_line"}``."""
    import json

    path = Path(path)
    if not path.exists():
        return {"ok": True, "lines": 0, "first_bad_line": None}
    prev = GENESIS
    count = 0
    with path.open(encoding="utf-8") as handle:
        for count, line in enumerate(handle, start=1):
            try:
                record = json.loads(line)
            except ValueError:
                return {"ok": False, "lines": count, "first_bad_line": count}
            if record.get("prev") != prev or record.get("hash") != _hash(record):
                return {"ok": False, "lines": count, "first_bad_line": count}
            prev = record["hash"]
    return {"ok": True, "lines": count, "first_bad_line": None}


def tail(path: str | Path, limit: int) -> list[dict[str, Any]]:
    import json
    from collections import deque

    path = Path(path)
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as handle:
        lines = deque(handle, maxlen=limit)
    out = []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        record.pop("prev", None)
        record.pop("hash", None)
        out.append(record)
    return out


def alert(text: str, environ: Mapping[str, str] | None = None, *, transport: Any = None) -> str:
    """Envía un resumen a Telegram si hay TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID. Devuelve el estado."""
    environ = os.environ if environ is None else environ
    token = environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        return "disabled"
    text = text[:900]
    try:
        import apprise  # opcional: pip install apprise
    except ImportError:
        apprise = None
    try:
        if apprise is not None and transport is None:
            notifier = apprise.Apprise()
            notifier.add(f"tgram://{token}/{chat}")
            return "sent" if notifier.notify(body=text, title="FinancIA2 (paper)") else "failed"
        import httpx

        with httpx.Client(timeout=5.0, transport=transport) as client:
            response = client.post(f"https://api.telegram.org/bot{token}/sendMessage",
                                   json={"chat_id": chat, "text": f"FinancIA2 (paper)\n{text}"})
        return "sent" if response.status_code == 200 else f"failed:{response.status_code}"
    except Exception as exc:  # una alerta nunca rompe una operación ni filtra el token
        return f"failed:{type(exc).__name__}"
