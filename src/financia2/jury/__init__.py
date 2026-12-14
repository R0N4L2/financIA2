"""Jurado de agentes de decisión (solo modo paper).

Varios jurados especialistas e independientes revisan cada señal y votan con una justificación.
Un agregador determinista decide APRUEBA / REDUCE / RECHAZA / VETO / SIN_QUORUM. El jurado solo
puede mantener o reducir el tamaño sugerido; el Risk Engine determinista conserva la última
palabra sobre cualquier orden. Ver ``docs/architecture/JURADO.md``.
"""
from financia2.jury.contracts import JurorRun, Stance, VerdictKind, Vote
from financia2.jury.deliberation import apply_jury, deliberate

__all__ = ["JurorRun", "Stance", "VerdictKind", "Vote", "apply_jury", "deliberate"]
