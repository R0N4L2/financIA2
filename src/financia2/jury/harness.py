"""Arnés efímero de los jurados: subir → actuar → salir, con contexto mínimo y presupuesto.

Ciclo de vida de cada jurado en cada señal:

1. **Subir**: se crea una instancia nueva con su fábrica (nunca se reutiliza: no hay estado entre
   señales ni entre jurados) y se le construye su paquete de contexto mínimo e inmutable.
2. **Medir**: se cuentan bytes y tokens estimados del paquete. Si excede el presupuesto, el jurado
   no se ejecuta y se abstiene (``contexto_excedido``): nunca se trunca en silencio.
3. **Actuar**: vota en un hilo con tiempo límite. Cualquier excepción, tiempo agotado o voto mal
   formado se convierte en abstención: el agregador exige quórum, así que un fallo no aprueba nada.
4. **Salir**: se descarta la instancia y queda solo un ``JurorRun`` serializable para la auditoría.

Los jurados corren en paralelo y aislados: ninguno ve el voto de otro antes de votar.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import Any

from financia2.jury.context import build_pack, measure_pack
from financia2.jury.contracts import Juror, JurorRun, Stance, Vote

JurorFactory = Callable[[], Juror]


@dataclass(frozen=True)
class HarnessLimits:
    max_context_tokens: int = 300   # presupuesto por jurado (tokens estimados del paquete)
    timeout_seconds: float = 20.0   # por jurado; las reglas tardan milisegundos, un LLM segundos
    max_workers: int = 5


def _abstention(juror_name: str, reason: str, backend: str = "reglas") -> Vote:
    return Vote(juror_name, Stance.ABSTENCION, 0.0, reason, {}, backend)


class JuryHarness:
    def __init__(self, factories: Sequence[JurorFactory], limits: HarnessLimits | None = None):
        if not factories:
            raise ValueError("el jurado necesita al menos un miembro")
        self.factories = tuple(factories)
        self.limits = limits or HarnessLimits()

    def _lifecycle(self, factory: JurorFactory, report: Mapping[str, Any]) -> tuple[Juror, Mapping[str, Any],
                                                                                    int, int]:
        juror = factory()  # subir: instancia nueva, sin estado previo
        pack = build_pack(report, juror.needs)
        chars, tokens = measure_pack(pack)
        return juror, pack, chars, tokens

    @staticmethod
    def _act(juror: Juror, pack: Mapping[str, Any]) -> tuple[Vote, float]:
        start = time.perf_counter()
        vote = juror.vote(pack)
        return vote, (time.perf_counter() - start) * 1000

    def run(self, report: Mapping[str, Any]) -> list[JurorRun]:
        prepared = []
        for factory in self.factories:
            juror, pack, chars, tokens = self._lifecycle(factory, report)
            prepared.append((juror, pack, chars, tokens))

        runs: list[JurorRun | None] = [None] * len(prepared)
        executor = ThreadPoolExecutor(max_workers=max(1, min(self.limits.max_workers, len(prepared))),
                                      thread_name_prefix="jurado")
        futures = {}
        try:
            for i, (juror, pack, chars, tokens) in enumerate(prepared):
                if tokens > self.limits.max_context_tokens:
                    runs[i] = JurorRun(
                        _abstention(juror.name, f"Contexto de {tokens} tokens supera el presupuesto de "
                                                f"{self.limits.max_context_tokens}."),
                        chars, tokens, len(pack), 0.0, "contexto_excedido")
                    continue
                futures[i] = executor.submit(self._act, juror, pack)
            deadline = time.monotonic() + self.limits.timeout_seconds
            for i, future in futures.items():
                juror, pack, chars, tokens = prepared[i]
                backend = getattr(juror, "backend", "reglas")
                try:
                    vote, latency = future.result(timeout=max(0.0, deadline - time.monotonic()))
                    if not isinstance(vote, Vote) or vote.juror != juror.name:
                        raise TypeError("voto mal formado o de otro jurado")
                    outcome = getattr(juror, "last_outcome", None) or "ok"
                    runs[i] = JurorRun(vote, chars, tokens, len(pack), latency, outcome,
                                       getattr(juror, "last_error", None))
                except FutureTimeout:
                    future.cancel()
                    runs[i] = JurorRun(_abstention(juror.name, "Tiempo agotado: el jurado no votó.", backend),
                                       chars, tokens, len(pack), self.limits.timeout_seconds * 1000, "timeout")
                except Exception as exc:  # un jurado roto no debe tumbar la deliberación
                    runs[i] = JurorRun(_abstention(juror.name, "Error interno del jurado: se abstiene.", backend),
                                       chars, tokens, len(pack), 0.0, "error", f"{type(exc).__name__}: {exc}"[:300])
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
            # salir: las instancias se descartan aquí; solo sobreviven los JurorRun serializables
            prepared.clear()
        return [run for run in runs if run is not None]
