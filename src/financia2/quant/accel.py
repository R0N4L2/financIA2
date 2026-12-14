"""Optional native acceleration (Numba) with an exact pure-Python fallback.

Numba is an *optional* dependency (extra ``speed``; the Windows installer adds it). When it is
missing, or ``FINANCIA2_DISABLE_NUMBA=1`` is set, every kernel here runs as ordinary Python and
callers use their original implementation, so results never depend on its presence.

Exactness: kernels are compiled without ``fastmath`` and perform the same IEEE-754 operations in
the same order as the Python code they replace, so outputs are bit-for-bit identical
(``tests/test_accel_equivalence.py``). ``cache=True`` stores the machine code next to this file
(``__pycache__``) so only the very first run pays the compile time (~1 s).
"""
from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any, TypeVar

F = TypeVar("F", bound=Callable[..., Any])


def _load_numba() -> Any:
    if os.environ.get("FINANCIA2_DISABLE_NUMBA", "").strip().lower() in {"1", "true", "yes", "si", "sí"}:
        return None
    try:
        import numba
    except Exception:  # ImportError or a broken native install: fall back to Python silently
        return None
    return numba


_NUMBA = _load_numba()
NUMBA_AVAILABLE = _NUMBA is not None


def njit(func: F) -> F:
    """``numba.njit(cache=True, nogil=True)`` when available; otherwise the function unchanged."""
    if _NUMBA is None:
        return func
    return _NUMBA.njit(cache=True, nogil=True)(func)


def backend() -> str:
    return f"numba {_NUMBA.__version__}" if _NUMBA is not None else "python"
