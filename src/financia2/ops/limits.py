"""Límite de hilos de las librerías numéricas, configurable y aplicado antes de importarlas.

Por defecto ``config/resource_policy.yaml`` (``process.polars_max_threads``, 4 en el perfil del
i7-11800H de 8 núcleos). ``FINANCIA2_THREADS`` lo sustituye para todas a la vez; una variable
concreta ya definida (p. ej. ``POLARS_MAX_THREADS``) siempre gana.
"""

from __future__ import annotations

import os
from pathlib import Path

THREAD_VARS = ("POLARS_MAX_THREADS", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
               "NUMEXPR_MAX_THREADS", "RAYON_NUM_THREADS")
DEFAULT_THREADS = 4


def _policy_threads(root: Path) -> int | None:
    path = root / "config" / "resource_policy.yaml"
    try:
        import yaml

        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        value = int((data.get("process") or {}).get("polars_max_threads"))
    except Exception:
        return None
    return value


def thread_count(root: Path | None = None, environ: dict[str, str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    cpus = os.cpu_count() or DEFAULT_THREADS
    raw = environ.get("FINANCIA2_THREADS", "").strip()
    value: int | None = None
    if raw:
        try:
            value = int(raw)
        except ValueError:
            value = None
    if value is None and root is not None:
        value = _policy_threads(root)
    return max(1, min(value or DEFAULT_THREADS, cpus))


def apply_thread_limits(root: Path | None = None, environ: dict[str, str] | None = None) -> int:
    """Fija las variables de hilos que no estén ya definidas. Devuelve el número aplicado."""
    environ = os.environ if environ is None else environ
    count = thread_count(root, environ)
    for name in THREAD_VARS:
        environ.setdefault(name, str(count))
    return count
