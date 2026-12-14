"""Gancho de jurado en el momento de la orden (complementa a :mod:`financia2.jury`).

El jurado de :mod:`financia2.jury` delibera al generar cada señal y su veredicto ya reduce el
``suggested_fraction`` guardado, que el gate respeta. Este gancho permite además consultar un
jurado justo antes de enviar una orden (p. ej. con datos intradía).

Reglas fijas, que ningún jurado puede cambiar:
- El jurado se consulta **después** de que el Risk Engine determinista haya aprobado la orden.
- El jurado solo puede **vetar**; nunca aprueba algo que el Risk Engine rechazó ni cambia límites.
- Las ventas (reducir riesgo) no se consultan: un jurado caído nunca impide salir de una posición.

Modos (``settings.agent_trading.order_jury``): ``off`` (no se consulta), ``advisory`` (se registra el
veredicto, no bloquea) y ``required`` (sin jurado disponible o con veto, la compra se rechaza).

Un jurado se registra en código con :func:`register` o, desde otro paquete, con un entry point
del grupo ``financia2.jury`` que apunte a un objeto (o fábrica sin argumentos) con
``verdict(request: dict) -> JuryVerdict | dict``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from importlib.metadata import entry_points
from typing import Any, Protocol

MODES = ("off", "advisory", "required")
ENTRY_POINT_GROUP = "financia2.jury"


@dataclass(frozen=True)
class JuryVerdict:
    approved: bool
    reason: str = ""
    source: str = "jury"
    confidence: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class JuryProvider(Protocol):
    def verdict(self, request: dict[str, Any]) -> JuryVerdict | dict[str, Any]: ...


_registered: JuryProvider | None = None


def register(provider: JuryProvider | None) -> None:
    """Registra (o con ``None`` quita) el jurado del proceso actual. Útil en tests y en el grafo de agentes."""
    global _registered
    _registered = provider


def load_provider() -> JuryProvider | None:
    if _registered is not None:
        return _registered
    for ep in entry_points(group=ENTRY_POINT_GROUP):
        obj = ep.load()
        return obj() if isinstance(obj, type) or (callable(obj) and not hasattr(obj, "verdict")) else obj
    return None


def _coerce(raw: JuryVerdict | dict[str, Any]) -> JuryVerdict:
    if isinstance(raw, JuryVerdict):
        return raw
    if isinstance(raw, dict) and isinstance(raw.get("approved"), bool):
        conf = raw.get("confidence")
        return JuryVerdict(raw["approved"], str(raw.get("reason", ""))[:300], str(raw.get("source", "jury"))[:60],
                           float(conf) if isinstance(conf, int | float) else None)
    raise TypeError("El jurado devolvió un veredicto sin 'approved' booleano")


def consult(mode: str, request: dict[str, Any], provider: JuryProvider | None = None) -> tuple[str | None, dict]:
    """Devuelve ``(motivo_de_rechazo | None, registro)``. Nunca lanza: un fallo del jurado se registra."""
    if mode not in MODES:
        return "JURY_MODE_INVALID", {"mode": mode}
    if mode == "off":
        return None, {"mode": "off"}
    try:
        provider = provider or load_provider()
    except Exception as exc:  # entry point roto
        provider, load_error = None, type(exc).__name__
    else:
        load_error = None
    if provider is None:
        record = {"mode": mode, "available": False, **({"error": load_error} if load_error else {})}
        return ("JURY_UNAVAILABLE" if mode == "required" else None), record
    try:
        verdict = _coerce(provider.verdict(request))
    except Exception as exc:
        record = {"mode": mode, "available": True, "error": type(exc).__name__}
        return ("JURY_ERROR" if mode == "required" else None), record
    record = {"mode": mode, "available": True, **verdict.to_dict()}
    if not verdict.approved and mode == "required":
        return "JURY_VETO", record
    return None, record
