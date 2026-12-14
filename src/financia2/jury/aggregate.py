"""Agregador del jurado: quórum, vetos y votación ponderada por confianza.

Reglas (en este orden):

1. Si la señal no propone abrir/mantener una posición con tamaño > 0, el veredicto es ``NO_APLICA``:
   los votos quedan como opinión informativa y nada cambia (el jurado nunca bloquea una salida).
2. ``SIN_QUORUM`` si votan (no se abstienen) menos de ``min_voters`` jurados → tamaño 0.
3. ``VETO`` si un jurado con derecho a veto vota EN_CONTRA con confianza ≥ ``veto_confidence`` → 0.
4. Puntuación = Σ peso·confianza·signo / Σ peso·confianza  (∈ [-1, 1]).
   ``APRUEBA`` si ≥ ``approve_score``; ``REDUCE`` (×``reduce_multiplier``) si ≥ 0; si no, ``RECHAZA``.

El tamaño final nunca supera al sugerido por la señal: el jurado solo puede reducir. Después, el
Risk Engine determinista sigue validando cada orden de paper trading.
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from financia2.jury.contracts import ENTRY_ACTIONS, JurorRun, Stance, VerdictKind

DEFAULT_WEIGHTS = {"tendencia": 1.0, "estadistico": 1.5, "riesgo": 1.5, "regimen": 1.0, "abogado_diablo": 1.0}
DEFAULT_VETO = ("estadistico", "riesgo")

VERDICT_TEXT = {
    VerdictKind.APRUEBA: "El jurado respalda la señal con el tamaño sugerido.",
    VerdictKind.REDUCE: "El jurado tiene dudas: reduce el tamaño sugerido.",
    VerdictKind.RECHAZA: "La mayoría ponderada del jurado está en contra: no abrir posición.",
    VerdictKind.VETO: "Un miembro con derecho a veto se opone con alta confianza: no abrir posición.",
    VerdictKind.SIN_QUORUM: "No hay suficientes opiniones válidas: por prudencia, no abrir posición.",
    VerdictKind.NO_APLICA: "La señal no propone abrir posición: la opinión del jurado es informativa.",
}


@dataclass(frozen=True)
class AggregationRules:
    weights: Mapping[str, float] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    veto_jurors: tuple[str, ...] = DEFAULT_VETO
    veto_confidence: float = 0.8
    min_voters: int = 3
    approve_score: float = 0.34
    reduce_multiplier: float = 0.5

    def __post_init__(self) -> None:
        for name, value in (("veto_confidence", self.veto_confidence), ("approve_score", self.approve_score),
                            ("reduce_multiplier", self.reduce_multiplier)):
            if not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError(f"jury.{name} debe estar en [0, 1]")
        if int(self.min_voters) < 1:
            raise ValueError("jury.min_voters debe ser >= 1")
        for juror, weight in self.weights.items():
            if not isinstance(weight, (int, float)) or not math.isfinite(weight) or weight < 0:
                raise ValueError(f"jury.weights.{juror} debe ser finito y >= 0")

    @classmethod
    def from_settings(cls, jury: Mapping[str, Any] | None) -> AggregationRules:
        jury = jury or {}
        base = cls()
        weights = {**DEFAULT_WEIGHTS, **{str(k): float(v) for k, v in (jury.get("weights") or {}).items()}}
        return cls(
            weights=weights,
            veto_jurors=tuple(jury.get("veto_jurors", base.veto_jurors)),
            veto_confidence=float(jury.get("veto_confidence", base.veto_confidence)),
            min_voters=int(jury.get("min_voters", base.min_voters)),
            approve_score=float(jury.get("approve_score", base.approve_score)),
            reduce_multiplier=float(jury.get("reduce_multiplier", base.reduce_multiplier)),
        )


@dataclass(frozen=True)
class Verdict:
    kind: VerdictKind
    score: float | None
    voters: int
    multiplier: float
    fraction_before: float
    fraction_after: float
    applies: bool
    veto_by: str | None

    def to_dict(self) -> dict[str, Any]:
        return {"verdict": self.kind.value, "verdict_text": VERDICT_TEXT[self.kind],
                "score": None if self.score is None else round(self.score, 4), "voters": self.voters,
                "multiplier": self.multiplier, "fraction_before_jury": self.fraction_before,
                "fraction_after_jury": self.fraction_after, "applies": self.applies, "veto_by": self.veto_by}


def aggregate(runs: Sequence[JurorRun], *, action: str, suggested_fraction: float,
              rules: AggregationRules) -> Verdict:
    fraction = float(suggested_fraction or 0.0)
    if not math.isfinite(fraction) or fraction < 0:
        fraction = 0.0
    votes = [run.vote for run in runs]
    active = [v for v in votes if v.stance is not Stance.ABSTENCION and rules.weights.get(v.juror, 0.0) > 0]
    numerator = sum(rules.weights[v.juror] * v.confidence * (1 if v.stance is Stance.A_FAVOR else -1)
                    for v in active)
    denominator = sum(rules.weights[v.juror] * v.confidence for v in active)
    score = numerator / denominator if denominator > 0 else None
    veto = next((v.juror for v in active if v.juror in rules.veto_jurors and v.stance is Stance.EN_CONTRA
                 and v.confidence >= rules.veto_confidence), None)

    applies = action in ENTRY_ACTIONS and fraction > 0
    if not applies:
        kind, multiplier = VerdictKind.NO_APLICA, 1.0
    elif len(active) < rules.min_voters or score is None:
        kind, multiplier = VerdictKind.SIN_QUORUM, 0.0
    elif veto:
        kind, multiplier = VerdictKind.VETO, 0.0
    elif score >= rules.approve_score:
        kind, multiplier = VerdictKind.APRUEBA, 1.0
    elif score >= 0:
        kind, multiplier = VerdictKind.REDUCE, float(rules.reduce_multiplier)
    else:
        kind, multiplier = VerdictKind.RECHAZA, 0.0
    after = math.floor(fraction * multiplier * 10_000) / 10_000  # redondeo hacia abajo: nunca supera
    after = min(after, fraction)
    return Verdict(kind, score, len(active), multiplier, round(fraction, 4), after, applies,
                   veto if kind is VerdictKind.VETO else None)
