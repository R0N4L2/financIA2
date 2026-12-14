"""Cliente HTTP mínimo de Alpaca (sin ``alpaca-py``, que arrastra pandas).

Solo conoce dos hosts: el de **paper trading** y el de datos de mercado. La URL de trading real
de Alpaca no aparece en el código, así que no hay forma de enviar órdenes reales por aquí.
Las claves se leen de ``.env`` (ALPACA_API_KEY / ALPACA_SECRET_KEY) y nunca se imprimen.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

import httpx

from financia2.ops.guard import assert_paper_url
from financia2.ops.output import ToolError

PAPER_TRADING_URL = "https://paper-api.alpaca.markets"
DATA_URL = "https://data.alpaca.markets"
_TIMEFRAMES = {"1m": "1Min", "5m": "5Min", "15m": "15Min", "30m": "30Min", "1h": "1Hour", "4h": "4Hour",
               "1d": "1Day", "1w": "1Week"}


def alpaca_timeframe(timeframe: str) -> str:
    try:
        return _TIMEFRAMES[timeframe]
    except KeyError as exc:
        raise ToolError("BAD_TIMEFRAME", f"Temporalidad no soportada por Alpaca: {timeframe}",
                        allowed=sorted(_TIMEFRAMES)) from exc


def has_keys(environ: Mapping[str, str] | None = None) -> bool:
    environ = os.environ if environ is None else environ
    return bool(environ.get("ALPACA_API_KEY", "").strip() and environ.get("ALPACA_SECRET_KEY", "").strip())


class AlpacaClient:
    def __init__(self, key_id: str, secret: str, *, transport: httpx.BaseTransport | None = None,
                 timeout: float = 15.0, feed: str = "iex"):
        if not key_id or not secret:
            raise ToolError("MISSING_KEYS", "Faltan ALPACA_API_KEY / ALPACA_SECRET_KEY en .env")
        assert_paper_url(PAPER_TRADING_URL, ("paper-api.",))
        headers = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret, "Accept": "application/json"}
        self.feed = feed  # "iex" es el feed gratuito; "sip" requiere suscripción
        self._trading = httpx.Client(base_url=PAPER_TRADING_URL, headers=headers, timeout=timeout,
                                     transport=transport)
        self._data = httpx.Client(base_url=DATA_URL, headers=headers, timeout=timeout, transport=transport)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, **kwargs: Any) -> AlpacaClient:
        environ = os.environ if environ is None else environ
        return cls(environ.get("ALPACA_API_KEY", "").strip(), environ.get("ALPACA_SECRET_KEY", "").strip(),
                   feed=environ.get("ALPACA_DATA_FEED", "iex").strip() or "iex", **kwargs)

    def close(self) -> None:
        self._trading.close()
        self._data.close()

    @staticmethod
    def _check(response: httpx.Response) -> Any:
        if response.status_code in (401, 403):
            raise ToolError("BROKER_AUTH", "Alpaca rechazó las claves (¿son de paper trading?)",
                            status=response.status_code)
        if response.status_code == 404:
            raise ToolError("NOT_FOUND", "Alpaca no encontró el recurso", status=404)
        if response.status_code >= 400:
            try:
                detail = response.json().get("message", "")
            except ValueError:
                detail = response.text[:200]
            raise ToolError("BROKER_ERROR", str(detail)[:200], status=response.status_code)
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    def trading(self, method: str, path: str, **kwargs: Any) -> Any:
        assert_paper_url(str(self._trading.base_url), ("paper-api.",))
        try:
            return self._check(self._trading.request(method, path, **kwargs))
        except httpx.HTTPError as exc:
            raise ToolError("NETWORK", f"Alpaca paper no responde: {type(exc).__name__}") from exc

    def data(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            return self._check(self._data.get(path, params=params))
        except httpx.HTTPError as exc:
            raise ToolError("NETWORK", f"Alpaca Data no responde: {type(exc).__name__}") from exc

    # --- datos de mercado -------------------------------------------------------------------
    def bars(self, ticker: str, timeframe: str, limit: int) -> list[dict[str, Any]]:
        """Últimas ``limit`` velas (más reciente al final). Campos Alpaca: t,o,h,l,c,v."""
        payload = self.data(f"/v2/stocks/{ticker}/bars", {
            "timeframe": alpaca_timeframe(timeframe), "limit": int(limit), "feed": self.feed,
            "sort": "desc", "adjustment": "all"})
        bars = (payload or {}).get("bars") or []
        return list(reversed(bars))

    def latest_quote(self, ticker: str) -> dict[str, Any]:
        payload = self.data(f"/v2/stocks/{ticker}/quotes/latest", {"feed": self.feed})
        return (payload or {}).get("quote") or {}

    def latest_trade(self, ticker: str) -> dict[str, Any]:
        payload = self.data(f"/v2/stocks/{ticker}/trades/latest", {"feed": self.feed})
        return (payload or {}).get("trade") or {}
