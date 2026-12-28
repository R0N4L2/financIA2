"""Elige el broker paper/testnet de cada mercado y abre DuckDB para las herramientas del agente."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

import duckdb

from financia2.ops import alpaca_http
from financia2.ops.brokers.base import Broker
from financia2.ops.output import ToolError
from financia2.storage.duckdb_store import DuckDBStore

BACKENDS = ("auto", "local", "alpaca_paper", "ccxt_testnet")


def is_locked(exc: BaseException) -> bool:
    """¿El error se debe a que otro proceso tiene abierta la base? (los textos cambian según el sistema)."""
    if isinstance(exc, ToolError):
        return exc.code == "DB_LOCKED"
    text = str(exc).lower()
    return isinstance(exc, duckdb.IOException) and any(
        hint in text for hint in ("lock", "being used by another process", "already open"))


def open_store(settings: Mapping[str, Any]) -> DuckDBStore:
    storage = settings["storage"]
    try:
        return DuckDBStore(storage["duckdb_path"], storage.get("duckdb_memory_limit", "3GB"),
                           int(storage.get("duckdb_threads", 4)))
    except Exception as exc:  # p. ej. otro proceso tiene la base abierta (Windows bloquea el archivo)
        if is_locked(exc):
            raise ToolError("DB_LOCKED", "DuckDB está abierta por otro proceso; reintenta en un momento") from exc
        raise


def crypto_exchange(settings: Mapping[str, Any], environ: Mapping[str, str]) -> str:
    return (environ.get("CRYPTO_EXCHANGE", "").strip() or environ.get("FINANCIA2_EXCHANGE", "").strip()
            or settings.get("market_data", {}).get("default_crypto_exchange") or "binance")


def resolve_backend(market: str, settings: Mapping[str, Any], environ: Mapping[str, str]) -> str:
    from financia2.ops.gate import AgentConfig

    choice = AgentConfig.from_settings(settings).backends.get(market, "auto")
    if choice not in BACKENDS:
        raise ToolError("BAD_CONFIG", f"agent_trading.backends.{market} inválido: {choice}", allowed=list(BACKENDS))
    if choice != "auto":
        return choice
    if market == "us":
        return "alpaca_paper" if alpaca_http.has_keys(environ) else "local"
    has_testnet_keys = environ.get("CRYPTO_TESTNET_API_KEY", "").strip() and environ.get("CRYPTO_TESTNET_SECRET",
                                                                                       "").strip()
    return "ccxt_testnet" if has_testnet_keys else "local"


def build_broker(market: str, settings: Mapping[str, Any], store: DuckDBStore,
                 environ: Mapping[str, str] | None = None) -> Broker:
    environ = os.environ if environ is None else environ
    if market not in ("crypto", "us"):
        raise ToolError("BAD_MARKET", "Mercado: crypto | us")
    backend = resolve_backend(market, settings, environ)
    if market == "us" and backend == "alpaca_paper":
        from financia2.ops.brokers.alpaca import AlpacaPaperBroker

        return AlpacaPaperBroker.from_env(environ)
    if market == "crypto" and backend == "ccxt_testnet":
        from financia2.ops.brokers.ccxt_testnet import CCXTTestnetBroker

        return CCXTTestnetBroker.from_env(crypto_exchange(settings, environ), environ)
    if backend != "local":
        raise ToolError("BAD_CONFIG", f"El backend {backend} no sirve para el mercado {market}")

    from financia2.ops import market as mk
    from financia2.ops.brokers.local import LocalPaperBroker
    from financia2.ops.gate import AgentConfig, effective_limits
    from financia2.risk.engine import RiskEngine

    cfg = AgentConfig.from_settings(settings)
    exchange_id = settings.get("market_data", {}).get("default_crypto_exchange") or "binance"
    exchange_id = environ.get("FINANCIA2_EXCHANGE", "").strip() or exchange_id

    def quote_fn(symbol: str):
        if market == "crypto":
            return mk.crypto_quote(symbol, exchange_id=exchange_id)
        return mk.stock_quote(symbol, environ=environ)

    trading = settings.get("trading", {})
    return LocalPaperBroker(market, store, RiskEngine(effective_limits(settings, cfg.risk_overrides)), quote_fn,
                            initial_balances=cfg.initial_balances[market],
                            fees_bps=float(trading.get("fees_bps", 10.0)),
                            slippage_bps=float(trading.get("slippage_bps", 5.0)))
