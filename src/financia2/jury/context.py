"""Paquetes de contexto mínimos para cada jurado (optimización de contexto).

Cada jurado declara en ``needs`` los campos que usa. El arnés proyecta el informe de la señal a
solo esos campos, redondeados, en un diccionario plano e inmutable. Así:

- un jurado no ve nada que no necesite (ni saldos, ni claves, ni texto no confiable de noticias);
- el contexto es pequeño y medible (bytes y tokens estimados) y tiene un presupuesto;
- el mismo paquete sirve para el jurado de reglas y para el opcional con LLM.

Los tokens se estiman con ``ceil(bytes / 3)`` sobre el JSON compacto: una cota conservadora para
JSON numérico (los tokenizadores de Claude rinden ~3,5-4 bytes/token en este tipo de texto).
El backend LLM registra además el recuento real que devuelve la API.
"""
from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Any

Path = tuple[str, ...]


def _get(report: Mapping[str, Any], path: Path) -> Any:
    node: Any = report
    for key in path:
        if not isinstance(node, Mapping) or key not in node:
            return None
        node = node[key]
    return node


def _stop_distance(report: Mapping[str, Any]) -> float | None:
    close, stop = report.get("close"), report.get("stop_price")
    if not isinstance(close, (int, float)) or not isinstance(stop, (int, float)) or close <= 0:
        return None
    return (close - stop) / close


def _failures_count(report: Mapping[str, Any]) -> int | None:
    failures = _get(report, ("validation", "failures"))
    return len(failures) if isinstance(failures, list) else None


# Catálogo de campos que un jurado puede pedir: nombre corto -> ruta en el informe o función.
FIELDS: dict[str, Path | Callable[[Mapping[str, Any]], Any]] = {
    # Señal
    "action": ("action",),
    "status": ("status",),
    "asset_class": ("asset_class",),
    "timeframe": ("timeframe",),
    "bars_per_year": ("bars_per_year",),
    "close": ("close",),
    "suggested_fraction": ("suggested_fraction",),
    "target_exposure": ("target_exposure",),
    "stop_distance": _stop_distance,
    # Indicadores (vela cerrada)
    "ema_20": ("indicators", "ema_20"),
    "ema_50": ("indicators", "ema_50"),
    "sma_200": ("indicators", "sma_200"),
    "rsi_14": ("indicators", "rsi_14"),
    "macd": ("indicators", "macd"),
    "macd_signal": ("indicators", "macd_signal"),
    # Validación walk-forward (fuera de muestra y holdout)
    "validated": ("validation", "validated"),
    "failures_count": _failures_count,
    "n_trials": ("validation", "n_trials"),
    "effective_trials": ("validation", "effective_trials"),
    "dsr": ("validation", "deflated_sharpe_oos"),
    "oos_sharpe": ("validation", "oos", "sharpe"),
    "oos_psr": ("validation", "oos", "psr"),
    "oos_trades": ("validation", "oos", "trades"),
    "oos_max_drawdown": ("validation", "oos", "max_drawdown"),
    "oos_total_return": ("validation", "oos", "total_return"),
    "bench_oos_sharpe": ("validation", "oos_benchmark", "sharpe"),
    "bench_oos_total_return": ("validation", "oos_benchmark", "total_return"),
    "bench_oos_annual_vol": ("validation", "oos_benchmark", "annual_volatility"),
    "holdout_sharpe": ("validation", "holdout", "sharpe"),
    "holdout_total_return": ("validation", "holdout", "total_return"),
    "bench_holdout_sharpe": ("validation", "holdout_benchmark", "sharpe"),
    # Riesgo de cola
    "cvar_99_1d": ("risk", "cvar_99_1d_used"),
    "cvar_source": ("risk", "cvar_source"),
    "max_cvar_fraction": ("risk", "max_position_cvar_fraction"),
    "fraction_cap_from_cvar": ("risk", "fraction_cap_from_cvar"),
    "current_vol": ("risk", "asset", "current_vol"),
    "mcmc_converged": ("risk", "asset", "mcmc", "diagnostics", "converged"),
    "tail_nu": ("risk", "asset", "mcmc", "posterior", "nu", "p50"),
    "strategy_prob_sharpe_pos": ("risk", "strategy_oos", "bootstrap", "metrics", "prob_sharpe_positive"),
    "strategy_sharpe_p05": ("risk", "strategy_oos", "bootstrap", "metrics", "sharpe", "p05"),
    # Calidad de datos
    "stale": ("data_quality", "stale"),
    "rows": ("data_quality", "rows"),
    "largest_gap_bars": ("data_quality", "largest_gap_bars"),
    "last_bar_age_bars": ("data_quality", "last_bar_age_bars"),
}


def _compact(value: Any) -> Any:
    """Redondea a 4 cifras significativas (suficiente para decidir, menos tokens)."""
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return float(f"{value:.4g}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return _compact(number)


def build_pack(report: Mapping[str, Any], needs: Sequence[str]) -> Mapping[str, Any]:
    """Proyecta el informe a los campos pedidos. Campos desconocidos son un error de programación."""
    pack: dict[str, Any] = {}
    for name in needs:
        if name not in FIELDS:
            raise KeyError(f"campo de contexto desconocido: {name}")
        source = FIELDS[name]
        value = source(report) if callable(source) else _get(report, source)
        if isinstance(value, (Mapping, list, tuple)):
            raise TypeError(f"el campo {name} no es escalar; el paquete debe ser plano")
        pack[name] = _compact(value)
    return MappingProxyType(pack)


def serialize_pack(pack: Mapping[str, Any]) -> str:
    """JSON compacto y determinista (claves ordenadas): mismo paquete -> mismos bytes (caché de prompt)."""
    return json.dumps(dict(pack), ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text.encode("utf-8")) / 3)


def measure_pack(pack: Mapping[str, Any]) -> tuple[int, int]:
    """(bytes, tokens estimados) del paquete serializado."""
    text = serialize_pack(pack)
    return len(text.encode("utf-8")), estimate_tokens(text)
