"""Salida JSON minificada y acotada para las herramientas del agente.

Usa ``orjson`` si está instalado (más rápido) y si no la librería estándar, con el mismo
resultado: sin espacios, UTF-8 y claves en el orden de inserción.
"""

from __future__ import annotations

import json
import math
import sys
from datetime import date, datetime
from decimal import Decimal
from typing import Any, NoReturn

try:  # pragma: no cover - depende del entorno
    import orjson
except ImportError:  # pragma: no cover
    orjson = None

# Tope duro de cualquier salida (≈ 2.300 tokens). Las CLIs ya limitan filas con --limit;
# esto es la red de seguridad para que nunca se vuelque algo enorme en el contexto.
MAX_OUTPUT_CHARS = 8000


def _default(value: Any) -> Any:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if hasattr(value, "item"):  # escalares numpy
        return value.item()
    if isinstance(value, set | frozenset | tuple):
        return list(value)
    return str(value)


def _clean(value: Any) -> Any:
    """NaN/inf no son JSON válido: se convierten en null."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_clean(v) for v in value]
    return value


def dumps(payload: Any) -> str:
    payload = _clean(payload)
    if orjson is not None:
        return orjson.dumps(payload, default=_default).decode("utf-8")
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=_default, allow_nan=False)


def round_sig(value: float | None, digits: int = 6) -> float | int | None:
    """Redondea a ``digits`` cifras significativas (precios y volúmenes compactos)."""
    if value is None:
        return None
    value = float(value)
    if not math.isfinite(value):
        return None
    if value == 0:
        return 0
    rounded = round(value, digits - 1 - int(math.floor(math.log10(abs(value)))))
    return int(rounded) if rounded == int(rounded) and abs(rounded) < 2**53 else rounded


def emit(payload: Any) -> None:
    text = dumps(payload)
    if len(text) > MAX_OUTPUT_CHARS:
        text = dumps({"ok": False, "error": "OUTPUT_TOO_LARGE", "chars": len(text),
                      "hint": "Reduce --limit o filtra con SQL"})
    # Siempre UTF-8, también en la consola de Windows (cp1252), para que nunca falle por un acento.
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None:
        sys.stdout.flush()
        buffer.write((text + "\n").encode("utf-8"))
        buffer.flush()
    else:  # p. ej. un StringIO en tests
        sys.stdout.write(text + "\n")
        sys.stdout.flush()


class ToolError(Exception):
    """Error esperado de una herramienta: se imprime como JSON y sale con código 1."""

    def __init__(self, code: str, message: str = "", **extra: Any):
        super().__init__(message or code)
        self.code, self.message, self.extra = code, message, extra

    def payload(self) -> dict[str, Any]:
        data: dict[str, Any] = {"ok": False, "error": self.code}
        if self.message:
            data["msg"] = self.message
        data.update(self.extra)
        return data


def fail(code: str, message: str = "", exit_code: int = 1, **extra: Any) -> NoReturn:
    emit(ToolError(code, message, **extra).payload())
    raise SystemExit(exit_code)
