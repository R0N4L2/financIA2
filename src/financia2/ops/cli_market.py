"""``financia2 market ...``: datos de mercado compactos para el agente.

Cada comando imprime UNA línea de JSON minificado en stdout (nada más) y sale con código 1 y
``{"ok":false,...}`` si algo falla. Solo lectura: ningún comando envía órdenes.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

import typer

from financia2.ops import market as mk
from financia2.ops import polymarket as pm
from financia2.ops.brokers.base import Quote
from financia2.ops.output import ToolError, emit

market_app = typer.Typer(
    help="Datos de mercado en JSON compacto (solo lectura, sin órdenes). --limit es obligatorio.",
    no_args_is_help=True, add_completion=False)

_MARKET_HELP = "Mercado: crypto (pares BASE/QUOTE) o us (acciones/ETF de EE. UU.)"


def _settings() -> dict[str, Any]:
    from financia2.config import load_settings  # carga también .env

    return load_settings()


def _exchange(option: str | None, settings: dict[str, Any]) -> str:
    return (option or os.environ.get("FINANCIA2_EXCHANGE", "").strip()
            or settings.get("market_data", {}).get("default_crypto_exchange") or "binance")


def _run(build: Callable[[], Any]) -> None:
    """Ejecuta, imprime la línea JSON y traduce errores esperados a código de salida 1."""
    try:
        payload = build()
    except ToolError as err:
        emit(err.payload())
        raise typer.Exit(1) from None
    except ValueError as err:  # normalize_symbol
        emit(ToolError("BAD_SYMBOL", str(err)[:200]).payload())
        raise typer.Exit(1) from None
    emit(payload.to_dict() if isinstance(payload, Quote) else payload)


@market_app.command("crypto-ohlcv")
def crypto_ohlcv(
    symbol: str = typer.Argument(..., help="Par cripto, p. ej. BTC/USDT"),
    timeframe: str = typer.Argument(..., help="Temporalidad: 1m, 5m, 15m, 30m, 1h, 4h, 1d, 1w"),
    limit: int = typer.Option(..., "--limit", min=1, max=mk.MAX_OHLCV_LIMIT, help="Número de velas (1-500)"),
    exchange: str | None = typer.Option(None, "--exchange", help="Exchange CCXT (por defecto el de settings)"),
) -> None:
    """Últimas velas de un par cripto (endpoints públicos, sin claves)."""
    def build() -> Any:
        settings = _settings()
        return mk.crypto_ohlcv(symbol, timeframe, limit, exchange_id=_exchange(exchange, settings))

    _run(build)


@market_app.command("stock-ohlcv")
def stock_ohlcv(
    ticker: str = typer.Argument(..., help="Ticker de EE. UU., p. ej. SPY"),
    timeframe: str = typer.Argument(..., help="Temporalidad: 1m, 5m, 15m, 30m, 1h, 1d, 1w (4h solo Alpaca)"),
    limit: int = typer.Option(..., "--limit", min=1, max=mk.MAX_OHLCV_LIMIT, help="Número de velas (1-500)"),
) -> None:
    """Últimas velas de una acción/ETF: Alpaca IEX si hay claves, si no Yahoo Finance."""
    def build() -> Any:
        _settings()
        return mk.stock_ohlcv(ticker, timeframe, limit)

    _run(build)


@market_app.command("quote")
def quote(
    symbol: str = typer.Argument(..., help="BTC/USDT (crypto) o SPY (us)"),
    market: str = typer.Option(..., "--market", help=_MARKET_HELP),
    exchange: str | None = typer.Option(None, "--exchange", help="Exchange CCXT (solo crypto)"),
) -> None:
    """Cotización actual (bid, ask, last y hora de la fuente)."""
    def build() -> Any:
        settings = _settings()
        if market == "crypto":
            return mk.crypto_quote(symbol, exchange_id=_exchange(exchange, settings))
        if market == "us":
            return mk.stock_quote(symbol)
        raise ToolError("BAD_MARKET", f"Mercado desconocido: {market!r} (crypto | us)")

    _run(build)


@market_app.command("query")
def query(
    sql: str = typer.Argument(..., help="Una sola consulta SELECT. Vistas: ohlcv (Silver), gold; rt.* con --db"),
    limit: int = typer.Option(..., "--limit", min=1, max=mk.MAX_QUERY_LIMIT, help="Máximo de filas (1-200)"),
    db: bool = typer.Option(False, "--db", help="Adjunta la base DuckDB del proyecto como 'rt' (solo lectura)"),
) -> None:
    """SQL de solo lectura sobre el Data Lake (DuckDB en memoria, sin acceso fuera del lago)."""
    def build() -> Any:
        storage = _settings()["storage"]
        return mk.query(sql, limit, lake_root=storage["lake_root"], duckdb_path=storage["duckdb_path"],
                        include_db=db)

    _run(build)


@market_app.command("resumen")
def resumen(
    symbol: str = typer.Argument(..., help="BTC/USDT (crypto) o SPY (us)"),
    market: str = typer.Option(..., "--market", help=_MARKET_HELP),
    tf: list[str] = typer.Option(..., "--tf", help="Temporalidad; repetible: --tf 30m --tf 5m"),
    limit: int = typer.Option(..., "--limit", min=1, max=mk.MAX_SUMMARY_LIMIT, help="Velas por temporalidad"),
    exchange: str | None = typer.Option(None, "--exchange", help="Exchange CCXT (solo crypto)"),
) -> None:
    """Resumen INFORMATIVO multi-temporalidad (no es una señal de compra/venta)."""
    def build() -> Any:
        settings = _settings()
        source = {"exchange_id": _exchange(exchange, settings)} if market == "crypto" else {}
        return mk.summary(market, symbol, tf, limit, **source)

    _run(build)


@market_app.command("polymarket")
def polymarket(
    tema: str = typer.Argument(..., help="Tema a buscar, en inglés: bitcoin, fed, recession..."),
    limit: int = typer.Option(..., "--limit", min=1, max=pm.MAX_SEARCH_LIMIT, help="Máximo de mercados (1-30)"),
    min_liquidez: float = typer.Option(pm.DEFAULT_MIN_LIQUIDITY, "--min-liquidez", min=0,
                                       help="Descarta mercados con menos liquidez (USD)"),
    guardar: bool = typer.Option(False, "--guardar", help="Guarda la foto con su hora en el Data Lake (Bronze)"),
) -> None:
    """Probabilidades de eventos en Polymarket (INFORMATIVO: solo lectura, sin cuenta ni apuestas)."""
    def build() -> Any:
        lake_root = _settings()["storage"]["lake_root"] if guardar else None
        return pm.search(tema, limit, min_liquidity=min_liquidez, lake_root=lake_root)

    _run(build)


@market_app.command("polymarket-historial")
def polymarket_historial(
    market_id: str = typer.Argument(..., help="Id numérico que devuelve `market polymarket`"),
    limit: int = typer.Option(..., "--limit", min=1, max=pm.MAX_HISTORY_LIMIT, help="Número de puntos (1-200)"),
    tf: str = typer.Option("1d", "--tf", help="1d (toda la vida del mercado) o 1h (último mes)"),
) -> None:
    """Cómo ha cambiado la probabilidad de un mercado de Polymarket (INFORMATIVO)."""
    _run(lambda: pm.history(market_id, tf, limit))
