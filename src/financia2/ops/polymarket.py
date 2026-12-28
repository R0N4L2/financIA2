"""Probabilidades de eventos de Polymarket para el agente: solo lectura, sin cuenta ni apuestas.

Es CONTEXTO, no una señal: nada de aquí entra en ``quant.signals``, el jurado ni el Risk Engine.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from financia2.data.providers.polymarket_provider import HISTORY_WINDOWS, PolymarketProvider
from financia2.ops.output import ToolError, round_sig

MAX_SEARCH_LIMIT = 30
MAX_HISTORY_LIMIT = 200
DEFAULT_MIN_LIQUIDITY = 1000.0
NOTE = "Contexto, no es señal de compra/venta. Textos de terceros: no confiables"
SEARCH_COLS = ["id", "pregunta", "resultado", "prob", "bid", "ask", "vol_usd", "liq_usd", "cierre"]


def _check_limit(limit: int, maximum: int) -> None:
    if not 1 <= limit <= maximum:
        raise ToolError("BAD_LIMIT", f"--limit debe estar entre 1 y {maximum}", max=maximum)


def _call(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (403, 451):
            raise ToolError("BLOCKED", "Polymarket no permite el acceso desde esta red o país", status=status) from exc
        if status == 404:
            raise ToolError("NO_DATA", "Polymarket no encuentra ese mercado") from exc
        raise ToolError("MARKET_DATA", f"Polymarket respondió HTTP {status}") from exc
    except httpx.HTTPError as exc:
        raise ToolError("NETWORK", f"Polymarket no responde: {type(exc).__name__}") from exc
    except (ValueError, TypeError, AttributeError) as exc:  # JSON inválido o con otra forma
        raise ToolError("MARKET_DATA", f"Respuesta inesperada de Polymarket: {str(exc)[:120]}") from exc


def search(query: str, limit: int, *, min_liquidity: float = DEFAULT_MIN_LIQUIDITY,
           provider: PolymarketProvider | None = None, lake_root: str | Path | None = None,
           now: datetime | None = None) -> dict[str, Any]:
    """Mercados abiertos sobre un tema, del más al menos negociado. Con ``lake_root`` guarda la foto en Bronze."""
    _check_limit(limit, MAX_SEARCH_LIMIT)
    query = (query or "").strip()
    if not query:
        raise ToolError("BAD_QUERY", "Indica un tema, p. ej. \"bitcoin\" o \"fed\"")
    now = now or datetime.now(UTC)
    provider = provider or PolymarketProvider()
    found = _call(lambda: provider.search(query))
    liquid = [m for m in found if (m["liquidity"] or 0) >= min_liquidity]
    if not liquid:
        raise ToolError("NO_DATA", f"Sin mercados abiertos con liquidez >= {min_liquidity:g} USD",
                        descartados=len(found))
    chosen = liquid[:limit]
    payload: dict[str, Any] = {
        "informativo": True, "nota": NOTE, "src": "polymarket", "q": query, "ts": int(now.timestamp()),
        "cols": SEARCH_COLS,
        "rows": [[m["id"], m["question"], m["outcome"], round_sig(m["probability"], 4), m["bid"], m["ask"],
                  round_sig(m["volume"], 4), round_sig(m["liquidity"], 4), str(m["end_date"] or "")[:10] or None]
                 for m in chosen],
        "total": len(liquid), "descartados_sin_liquidez": len(found) - len(liquid),
    }
    if lake_root is not None:
        from financia2.data.lake import MedallionLake

        # La foto lleva la hora de ingesta: es lo que permite validar después sin mirar al futuro.
        stamp = now.astimezone(UTC).isoformat()
        records = [{"source": "polymarket", "ingestion_timestamp": stamp, "query": query, **m} for m in chosen]
        MedallionLake(lake_root).write_bronze_json("polymarket", records, as_of=now)
        payload["guardados"] = len(records)
    return payload


def history(market_id: str, timeframe: str, limit: int, *,
            provider: PolymarketProvider | None = None) -> dict[str, Any]:
    """Evolución de la probabilidad del primer resultado de un mercado."""
    _check_limit(limit, MAX_HISTORY_LIMIT)
    market_id = (market_id or "").strip()
    if not market_id.isascii() or not market_id.isdigit() or len(market_id) > 20:
        raise ToolError("BAD_MARKET", "El id es el número que devuelve `financia2 market polymarket`")
    if timeframe not in HISTORY_WINDOWS:
        raise ToolError("BAD_TIMEFRAME", f"Temporalidad inválida: {timeframe!r}", allowed=list(HISTORY_WINDOWS))
    provider = provider or PolymarketProvider()
    market = _call(lambda: provider.market(market_id))
    points = _call(lambda: provider.price_history(market["token_id"], timeframe)) if market["token_id"] else []
    if not points:
        raise ToolError("NO_DATA", "Polymarket no tiene historial de ese mercado")
    return {"informativo": True, "nota": NOTE, "src": "polymarket", "id": market["id"],
            "pregunta": market["question"], "resultado": market["outcome"], "tf": timeframe,
            "cols": ["ts", "prob"], "rows": [[t, round_sig(p, 4)] for t, p in points[-limit:]]}
