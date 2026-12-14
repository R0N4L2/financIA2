"""Bloqueo por código del trading real.

FinancIA2 no tiene ninguna ruta de ejecución real: los adaptadores solo conocen endpoints de
paper/testnet. Además, cualquier señal de configuración que pida modo real hace fallar *todas*
las órdenes (fail closed). Habilitar dinero real exige cambiar este código con una revisión
aparte (ver CLAUDE.md); no basta con editar ``.env`` ni ``settings.yaml``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from financia2.ops.output import ToolError

_TRUE = {"1", "true", "yes", "si", "sí", "on", "y"}
_FALSE = {"0", "false", "no", "off", "n"}


def _flag(environ: Mapping[str, str], name: str) -> bool | None:
    raw = environ.get(name)
    if raw is None or not raw.strip():
        return None
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ToolError("LIVE_BLOCKED", f"{name} tiene un valor no reconocido; se bloquea por seguridad")


def live_requests(settings: Mapping[str, Any], environ: Mapping[str, str] | None = None) -> list[str]:
    """Devuelve los motivos por los que la configuración pide (o podría pedir) modo real."""
    environ = os.environ if environ is None else environ
    reasons: list[str] = []
    trading = settings.get("trading", {})
    if trading.get("mode", "paper") != "paper":
        reasons.append("settings.trading.mode != paper")
    if trading.get("real_trading_enabled", False) is not False:
        reasons.append("settings.trading.real_trading_enabled != false")
    try:
        if _flag(environ, "LIVE_TRADING") is True:
            reasons.append("LIVE_TRADING=true")
        if _flag(environ, "ALPACA_PAPER") is False:
            reasons.append("ALPACA_PAPER=false")
        if _flag(environ, "CRYPTO_TESTNET") is False:
            reasons.append("CRYPTO_TESTNET=false")
    except ToolError as exc:
        reasons.append(exc.message)
    return reasons


def assert_paper_only(settings: Mapping[str, Any], environ: Mapping[str, str] | None = None) -> None:
    reasons = live_requests(settings, environ)
    if reasons:
        raise ToolError("LIVE_BLOCKED", "Trading real no soportado: solo paper/testnet", causes=reasons)


def assert_paper_url(url: str, allowed: tuple[str, ...]) -> None:
    """Comprueba que un endpoint de órdenes es de paper/testnet antes de enviar nada."""
    lowered = url.lower()
    if not any(marker in lowered for marker in allowed):
        raise ToolError("LIVE_BLOCKED", "El endpoint de órdenes no es de paper/testnet", url=url)
