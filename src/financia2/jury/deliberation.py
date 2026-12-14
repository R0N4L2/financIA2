"""Punto de entrada del jurado: delibera sobre un informe de señal y ajusta (solo a la baja) su tamaño."""
from __future__ import annotations

import math
from collections.abc import Mapping, MutableMapping
from datetime import UTC, datetime
from typing import Any

from financia2.jury.aggregate import AggregationRules, aggregate
from financia2.jury.contracts import ENTRY_ACTIONS
from financia2.jury.harness import HarnessLimits, JurorFactory, JuryHarness
from financia2.jury.jurors import DEFAULT_JURORS, JUROR_TYPES

SCHEMA_VERSION = 1
BACKENDS = ("reglas", "claude")


def jury_settings(settings: Mapping[str, Any]) -> dict[str, Any]:
    jury = dict(settings.get("jury") or {})
    backend = str(jury.get("backend", "reglas"))
    if backend not in BACKENDS:
        raise ValueError(f"jury.backend debe ser uno de: {', '.join(BACKENDS)}")
    jury["backend"] = backend
    return jury


def jury_enabled(settings: Mapping[str, Any]) -> bool:
    return bool((settings.get("jury") or {}).get("enabled", True))


def _rule_factories(jury: Mapping[str, Any]) -> list[JurorFactory]:
    names = jury.get("members") or [cls.name for cls in DEFAULT_JURORS]
    unknown = [n for n in names if n not in JUROR_TYPES]
    if unknown:
        raise ValueError(f"jury.members desconocidos: {', '.join(unknown)}")
    return [JUROR_TYPES[name] for name in names]


def build_harness(settings: Mapping[str, Any], *, actionable: bool = True) -> tuple[JuryHarness, str, str | None]:
    """(arnés, backend efectivo, nota). Si el backend LLM no está disponible se usa el de reglas.

    Con ``actionable=False`` (la señal no propone entrada) no se consulta al LLM: su opinión no
    cambiaría nada y costaría tokens; los jurados de reglas dan la opinión informativa."""
    jury = jury_settings(settings)
    factories = _rule_factories(jury)
    limits = HarnessLimits(
        max_context_tokens=int(jury.get("max_context_tokens", HarnessLimits.max_context_tokens)),
        timeout_seconds=float(jury.get("timeout_seconds", HarnessLimits.timeout_seconds)),
        max_workers=int(jury.get("max_workers", HarnessLimits.max_workers)),
    )
    if limits.max_context_tokens <= 0 or not math.isfinite(limits.timeout_seconds) or limits.timeout_seconds <= 0:
        raise ValueError("jury.max_context_tokens y jury.timeout_seconds deben ser positivos")
    backend, note = "reglas", None
    if jury["backend"] == "claude" and not actionable:
        note = "IA no consultada: la señal no propone abrir posición (opinión solo por reglas)."
    elif jury["backend"] == "claude":
        from financia2.jury import llm

        wrapped, note = llm.llm_factories(factories, jury)
        if wrapped is not None:
            factories, backend = wrapped, "claude"
    return JuryHarness(factories, limits), backend, note


def deliberate(report: Mapping[str, Any], settings: Mapping[str, Any], *,
               now: datetime | None = None) -> dict[str, Any]:
    """Convoca al jurado sobre ``report`` y devuelve la sección ``jury`` (JSON estricto)."""
    jury = jury_settings(settings)
    rules = AggregationRules.from_settings(jury)
    action = str(report.get("action", ""))
    fraction = float(report.get("suggested_fraction") or 0.0)
    harness, backend, note = build_harness(settings, actionable=action in ENTRY_ACTIONS and fraction > 0)
    runs = harness.run(report)
    verdict = aggregate(runs, action=action, suggested_fraction=fraction, rules=rules)
    titles = {cls.name: cls.title for cls in DEFAULT_JURORS}
    votes = [{**run.to_dict(), "title": titles.get(run.vote.juror, run.vote.juror),
              "weight": rules.weights.get(run.vote.juror, 0.0),
              "veto_right": run.vote.juror in rules.veto_jurors} for run in runs]
    tokens = [run.context_tokens for run in runs]
    return {
        "version": SCHEMA_VERSION,
        "backend": backend,
        **({"note": note} if note else {}),
        **verdict.to_dict(),
        "min_voters": rules.min_voters,
        "votes": votes,
        "context": {"total_tokens": sum(tokens), "max_tokens_per_juror": max(tokens, default=0),
                    "budget_tokens_per_juror": harness.limits.max_context_tokens,
                    "jurors": len(runs)},
        "deliberated_at_utc": (now or datetime.now(UTC)).astimezone(UTC).isoformat(),
    }


def apply_jury(report: MutableMapping[str, Any], settings: Mapping[str, Any], *,
               now: datetime | None = None) -> MutableMapping[str, Any]:
    """Añade ``report['jury']`` y ajusta ``suggested_fraction`` (solo puede bajar). Devuelve ``report``."""
    if not jury_enabled(settings):
        return report
    section = deliberate(report, settings, now=now)
    before = float(report.get("suggested_fraction") or 0.0)
    report["jury"] = section
    report["suggested_fraction"] = min(before, float(section["fraction_after_jury"]))
    return report
