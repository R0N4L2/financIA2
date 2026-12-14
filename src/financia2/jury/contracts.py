"""Contratos del jurado de decisión: votos, veredictos y la interfaz de un jurado.

Todo es inmutable y serializable a JSON estricto. Un jurado nunca recibe el informe completo ni
objetos con estado: recibe un ``ContextPack`` (ver :mod:`financia2.jury.context`) y devuelve un ``Vote``.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable


class Stance(StrEnum):
    """Postura de un jurado sobre «¿conviene actuar sobre esta señal con el tamaño sugerido?»."""

    A_FAVOR = "A_FAVOR"
    EN_CONTRA = "EN_CONTRA"
    ABSTENCION = "ABSTENCION"


class VerdictKind(StrEnum):
    """Veredicto del jurado. Solo puede mantener o reducir el tamaño, nunca aumentarlo."""

    APRUEBA = "APRUEBA"          # tamaño sugerido intacto
    REDUCE = "REDUCE"            # tamaño sugerido × reduce_multiplier
    RECHAZA = "RECHAZA"          # tamaño 0 (mayoría ponderada en contra)
    VETO = "VETO"                # tamaño 0 (un jurado con derecho a veto, muy seguro, en contra)
    SIN_QUORUM = "SIN_QUORUM"    # tamaño 0: no hay opinión suficiente (falla cerrado)
    NO_APLICA = "NO_APLICA"      # no hay entrada que juzgar (VENDER / NO OPERAR / tamaño 0): informativo


ENTRY_ACTIONS = frozenset({"COMPRAR", "MANTENER"})

MAX_RATIONALE_CHARS = 280


@dataclass(frozen=True)
class Vote:
    juror: str
    stance: Stance
    confidence: float
    rationale: str
    evidence: Mapping[str, Any] = field(default_factory=dict)
    backend: str = "reglas"

    def __post_init__(self) -> None:
        if not isinstance(self.stance, Stance):
            object.__setattr__(self, "stance", Stance(str(self.stance)))
        try:
            confidence = float(self.confidence)
        except (TypeError, ValueError):
            confidence = math.nan
        if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
            raise ValueError(f"confianza fuera de [0, 1]: {self.confidence!r}")
        object.__setattr__(self, "confidence", round(confidence, 4))
        text = " ".join(str(self.rationale or "").split())
        object.__setattr__(self, "rationale", text[:MAX_RATIONALE_CHARS])

    def to_dict(self) -> dict[str, Any]:
        return {"juror": self.juror, "stance": self.stance.value, "confidence": self.confidence,
                "rationale": self.rationale, "evidence": dict(self.evidence), "backend": self.backend}


@dataclass(frozen=True)
class JurorRun:
    """Lo que el arnés registra de un ciclo subir → actuar → salir de un jurado."""

    vote: Vote
    context_chars: int
    context_tokens: int
    context_fields: int
    latency_ms: float
    outcome: str  # "ok" | "error" | "timeout" | "contexto_excedido" | "respaldo_reglas"
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {**self.vote.to_dict(), "context_chars": self.context_chars,
                "context_tokens": self.context_tokens, "context_fields": self.context_fields,
                "latency_ms": round(self.latency_ms, 2), "outcome": self.outcome, "error": self.error}


@runtime_checkable
class Juror(Protocol):
    """Un jurado: declara qué campos necesita y vota sobre ellos. Sin estado entre señales."""

    name: str
    title: str
    needs: tuple[str, ...]

    def vote(self, pack: Mapping[str, Any]) -> Vote: ...
