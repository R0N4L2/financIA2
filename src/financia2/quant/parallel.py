"""Shared process pool for CPU-bound research work (scikit-learn fits hold the GIL, so threads
do not help; measured in docs/architecture/PERFORMANCE.md).

Design rules:
- Opt-out and conservative: ``FINANCIA2_WORKERS`` (default ``min(4, cpu_count // 2)``; ``1``
  disables the pool). Workers run with one OpenMP/BLAS thread each, so total CPU use stays at
  ``workers`` cores and never oversubscribes the laptop.
- Exact: tasks are independent pure functions; results are collected in submission order, so
  the output is identical to the sequential loop.
- Safe on Windows: ``spawn`` start method (the only one Windows has), the pool is created lazily
  once per process and reused, and any pool failure falls back to the sequential path.
- Small jobs never pay the start-up cost (``MIN_PARALLEL_TASKS``).
- Off by default for library use: ``spawn`` re-imports the caller's main module in each worker,
  which is only safe when that module guards its work with ``if __name__ == "__main__":``.
  Entry points that are known to be safe (the ``financia2`` CLI) call :func:`enable`; a script
  can do the same, or set ``FINANCIA2_WORKERS`` explicitly.
"""
from __future__ import annotations

import atexit
import logging
import multiprocessing as mp
import os
import pickle
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from typing import Any, TypeVar

T = TypeVar("T")
R = TypeVar("R")

MIN_PARALLEL_TASKS = 24
MAX_DEFAULT_WORKERS = 4
_LOG = logging.getLogger(__name__)
_POOL: ProcessPoolExecutor | None = None
_POOL_WORKERS = 0
_DISABLED = False
_ENABLED = False


def enable(on: bool = True) -> None:
    """Allow the process pool in this process (call it from a guarded entry point)."""
    global _ENABLED
    _ENABLED = on


def enabled() -> bool:
    return _ENABLED or bool(os.environ.get("FINANCIA2_WORKERS", "").strip())


def configured_workers() -> int:
    raw = os.environ.get("FINANCIA2_WORKERS", "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            _LOG.warning("FINANCIA2_WORKERS=%r no es un entero; se usa el valor por defecto", raw)
    return max(1, min(MAX_DEFAULT_WORKERS, (os.cpu_count() or 1) // 2))


def _init_worker() -> None:
    # One native thread per worker: parallelism comes from processes, not from nested pools.
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[var] = "1"
    try:
        from threadpoolctl import threadpool_limits

        threadpool_limits(limits=1)
    except Exception:  # threadpoolctl comes with scikit-learn; without it env vars suffice
        pass


def _get_pool(workers: int) -> ProcessPoolExecutor:
    global _POOL, _POOL_WORKERS
    if _POOL is None or _POOL_WORKERS != workers:
        shutdown()
        _POOL = ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn"),
                                    initializer=_init_worker)
        _POOL_WORKERS = workers
    return _POOL


def shutdown(wait: bool = True) -> None:
    global _POOL, _POOL_WORKERS
    if _POOL is not None:
        _POOL.shutdown(wait=wait, cancel_futures=True)
    _POOL, _POOL_WORKERS = None, 0


def _picklable(*objects: object) -> bool:
    # A task that cannot be pickled can leave a ProcessPoolExecutor unable to shut down, so it is
    # rejected up front (the work then runs sequentially and the pool stays healthy).
    try:
        for obj in objects:
            pickle.dumps(obj)
    except Exception:
        return False
    return True


atexit.register(shutdown)


def ordered_map(func: Callable[[T], R], items: Iterable[T], *, workers: int | None = None,
                min_tasks: int | None = None) -> list[R]:
    """``[func(x) for x in items]``, in a process pool when it pays off. ``func`` must be a
    module-level function and items picklable. Exceptions raised by ``func`` propagate."""
    global _DISABLED
    tasks: Sequence[T] = list(items)
    n_workers = configured_workers() if workers is None else max(1, workers)
    threshold = MIN_PARALLEL_TASKS if min_tasks is None else min_tasks
    if not enabled() or _DISABLED or n_workers <= 1 or len(tasks) < max(2, threshold):
        return [func(x) for x in tasks]
    if not _picklable(func, tasks[0]):
        _LOG.warning("Tarea no serializable para el pool de procesos; se ejecuta en secuencial")
        return [func(x) for x in tasks]
    try:
        pool = _get_pool(n_workers)
        chunk = max(1, len(tasks) // (4 * n_workers))
        return list(pool.map(func, tasks, chunksize=chunk))
    except (OSError, RuntimeError, ImportError, AttributeError, TypeError) as exc:
        # BrokenProcessPool is a RuntimeError; pickling errors are TypeError/AttributeError.
        _LOG.warning("Pool de procesos no disponible (%s); se continúa en secuencial", exc)
        _DISABLED = True
        shutdown(wait=False)  # a broken pool may never join its workers
        return [func(x) for x in tasks]


def describe() -> dict[str, Any]:
    return {"enabled": enabled(), "workers": configured_workers(), "min_parallel_tasks": MIN_PARALLEL_TASKS,
            "failed_and_disabled": _DISABLED}
