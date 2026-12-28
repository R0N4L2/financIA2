"""Datos de mercado compactos para el agente (solo lectura, sin claves de trading).

Funciones puras: devuelven dicts listos para ``financia2.ops.output.emit``; no imprimen nada.
Las velas salen como ``cols`` + ``rows`` (sin repetir nombres de campo) con 6 cifras
significativas y ``ts`` en segundos UTC (inicio de la vela), de la más antigua a la más reciente.
"""

from __future__ import annotations

import math
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, date, datetime
from datetime import time as dtime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import polars as pl

from financia2.ops.alpaca_http import AlpacaClient, has_keys
from financia2.ops.brokers.base import Quote, normalize_symbol
from financia2.ops.output import ToolError, round_sig
from financia2.quant.indicators import atr, rsi, sma

OHLCV_COLS = ["ts", "o", "h", "l", "c", "v"]
MAX_OHLCV_LIMIT = 500
MAX_QUERY_LIMIT = 200
MAX_SUMMARY_LIMIT = 300
MAX_SUMMARY_TIMEFRAMES = 4
QUERY_TIMEOUT_SECONDS = 30.0
INTRADAY_NOTE = "Intradía no validado: no es señal de compra/venta"

# yfinance: intervalo y periodo máximo fiable para cada temporalidad (Yahoo recorta el intradía).
_YAHOO_INTERVALS = {"1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1h", "1d": "1d", "1w": "1wk"}
_YAHOO_PERIODS = [("1d", 1), ("5d", 5), ("1mo", 30), ("3mo", 91), ("6mo", 182), ("1y", 365), ("2y", 730),
                  ("5y", 1826), ("10y", 3652), ("max", 10**6)]
_YAHOO_MAX_PERIOD = {"1m": "5d", "5m": "1mo", "15m": "1mo", "30m": "1mo", "1h": "1y", "1d": "max", "1w": "max"}
_TF_UNITS = {"m": 60, "h": 3600, "d": 86400, "w": 604800, "M": 2592000}
_DENIED_FIRST_WORD = re.compile(
    r"^\s*(pragma|set|reset|call|load|install|attach|detach|copy|export|import|checkpoint|use|vacuum)\b", re.I)

YahooFetch = Callable[[str, str, str], pl.DataFrame]


# --- utilidades -------------------------------------------------------------------------------
def timeframe_seconds(timeframe: str) -> int:
    """'5m' -> 300, '4h' -> 14400, '1d' -> 86400. ToolError si no se reconoce."""
    match = re.fullmatch(r"(\d{1,3})([mhdwM])", (timeframe or "").strip())
    if not match or int(match.group(1)) == 0:
        raise ToolError("BAD_TIMEFRAME", f"Temporalidad inválida: {timeframe!r} (p. ej. 1m, 5m, 1h, 1d)")
    return int(match.group(1)) * _TF_UNITS[match.group(2)]


def _check_limit(limit: int, maximum: int) -> int:
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= maximum:
        raise ToolError("BAD_LIMIT", f"--limit debe estar entre 1 y {maximum}", max=maximum)
    return limit


def _parse_iso_ms(value: Any) -> int | None:
    """ISO 8601 (incluidos nanosegundos y 'Z') -> epoch ms. None si no hay dato."""
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)  # Python solo admite microsegundos
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp() * 1000)


def _positive(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _candles_payload(symbol: str, timeframe: str, source: str, rows: list[list[float]],
                     now: float | None = None) -> dict[str, Any]:
    """rows: [[ts_seconds, o, h, l, c, v], ...] ordenadas de antigua a reciente."""
    out_rows = [[int(r[0])] + [round_sig(x, 6) for x in r[1:6]] for r in rows]
    now = time.time() if now is None else now
    last_closed = bool(out_rows) and now >= out_rows[-1][0] + timeframe_seconds(timeframe)
    return {"s": symbol, "tf": timeframe, "src": source, "cols": OHLCV_COLS, "rows": out_rows,
            "last_closed": last_closed}


# --- cripto (CCXT público) --------------------------------------------------------------------
def _make_exchange(exchange_id: str) -> Any:
    try:
        import ccxt
    except ImportError as exc:
        raise ToolError("MISSING_DEPENDENCY", "Falta ccxt: pip install -e '.[providers]'") from exc
    exchange_id = (exchange_id or "").strip().lower()
    if exchange_id not in getattr(ccxt, "exchanges", []):
        raise ToolError("BAD_EXCHANGE", f"Exchange desconocido para CCXT: {exchange_id!r}")
    # Sin claves: solo endpoints públicos de datos.
    return getattr(ccxt, exchange_id)({"enableRateLimit": True, "timeout": 15000})


def _ccxt_error(exc: Exception) -> ToolError:
    detail = f"{type(exc).__name__}: {str(exc)[:160]}"
    try:
        import ccxt
    except ImportError:  # pragma: no cover
        return ToolError("MARKET_DATA", detail)
    if isinstance(exc, ccxt.BadSymbol):
        return ToolError("BAD_SYMBOL", detail)
    if isinstance(exc, ccxt.NetworkError):
        return ToolError("NETWORK", detail)
    return ToolError("MARKET_DATA", detail)


def _ccxt_call(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001 - cualquier fallo de red/exchange es un ToolError compacto
        raise _ccxt_error(exc) from exc


def crypto_ohlcv(symbol: str, timeframe: str, limit: int, *, exchange_id: str = "binance",
                 exchange: Any | None = None, now: float | None = None) -> dict[str, Any]:
    """Últimas ``limit`` velas de un par cripto vía endpoints públicos de CCXT."""
    symbol = normalize_symbol("crypto", symbol)
    _check_limit(limit, MAX_OHLCV_LIMIT)
    timeframe_seconds(timeframe)
    exchange = exchange if exchange is not None else _make_exchange(exchange_id)
    supported = getattr(exchange, "timeframes", None)
    if isinstance(supported, Mapping) and supported and timeframe not in supported:
        raise ToolError("BAD_TIMEFRAME", f"{exchange_id} no ofrece {timeframe}", allowed=sorted(supported))
    raw = _ccxt_call(lambda: exchange.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)) or []
    if not raw:
        raise ToolError("NO_DATA", f"{exchange_id} no devolvió velas para {symbol} {timeframe}")
    rows = sorted(([int(r[0]) // 1000, r[1], r[2], r[3], r[4], r[5] or 0] for r in raw), key=lambda r: r[0])
    return _candles_payload(symbol, timeframe, f"ccxt:{exchange_id}", rows[-limit:], now)


def crypto_quote(symbol: str, *, exchange_id: str = "binance", exchange: Any | None = None) -> Quote:
    symbol = normalize_symbol("crypto", symbol)
    exchange = exchange if exchange is not None else _make_exchange(exchange_id)
    ticker = _ccxt_call(lambda: exchange.fetch_ticker(symbol)) or {}
    stamp = ticker.get("timestamp")
    return Quote(symbol=symbol, bid=_positive(ticker.get("bid")), ask=_positive(ticker.get("ask")),
                 last=_positive(ticker.get("last")), timestamp_ms=int(stamp) if stamp else None,
                 source=f"ccxt:{exchange_id}")


# --- acciones EE. UU. (Alpaca IEX o Yahoo) ----------------------------------------------------
def _alpaca(environ: Mapping[str, str] | None, client: AlpacaClient | None) -> tuple[AlpacaClient | None, bool]:
    """(cliente, creado_aquí). None si no hay claves: se usará Yahoo."""
    if client is not None:
        return client, False
    if has_keys(environ):
        return AlpacaClient.from_env(environ), True
    return None, False


def _default_yahoo(ticker: str, period: str, interval: str) -> pl.DataFrame:
    from financia2.data.providers.yahoo_provider import YahooMarketDataProvider

    return YahooMarketDataProvider().fetch_ohlcv(ticker, period=period, interval=interval)


def _yahoo_period(timeframe: str, limit: int) -> str:
    seconds = timeframe_seconds(timeframe)
    if seconds < 86400:  # sesión regular ≈ 6,5 h, 5 días de cada 7
        days = math.ceil(limit * seconds / (6.5 * 3600)) * 7 / 5 + 3
    else:
        days = limit * seconds / 86400 * (7 / 5 if timeframe == "1d" else 1) + 10
    chosen = next(name for name, span in _YAHOO_PERIODS if span >= days)
    cap = _YAHOO_MAX_PERIOD[timeframe]
    names = [name for name, _ in _YAHOO_PERIODS]
    return chosen if names.index(chosen) <= names.index(cap) else cap


def _yahoo_frame(ticker: str, timeframe: str, period: str, yahoo: YahooFetch | None) -> pl.DataFrame:
    fetch = yahoo or _default_yahoo
    try:
        frame = fetch(ticker, period, _YAHOO_INTERVALS[timeframe])
    except ValueError as exc:
        raise ToolError("NO_DATA", f"Yahoo sin datos para {ticker} {timeframe}") from exc
    except RuntimeError as exc:
        raise ToolError("MISSING_DEPENDENCY", str(exc)[:160]) from exc
    except Exception as exc:  # noqa: BLE001
        raise ToolError("NETWORK", f"Yahoo no responde: {type(exc).__name__}") from exc
    if frame is None or frame.height == 0:
        raise ToolError("NO_DATA", f"Yahoo sin datos para {ticker} {timeframe}")
    return frame.sort("timestamp")


def stock_ohlcv(ticker: str, timeframe: str, limit: int, *, environ: Mapping[str, str] | None = None,
                client: AlpacaClient | None = None, yahoo: YahooFetch | None = None,
                now: float | None = None) -> dict[str, Any]:
    """Velas de una acción/ETF: Alpaca (feed IEX) si hay claves; si no, Yahoo Finance."""
    ticker = normalize_symbol("us", ticker)
    _check_limit(limit, MAX_OHLCV_LIMIT)
    timeframe_seconds(timeframe)
    alpaca, owned = _alpaca(environ, client)
    if alpaca is not None:
        try:
            bars = alpaca.bars(ticker, timeframe, limit)
        finally:
            if owned:
                alpaca.close()
        rows = []
        for bar in bars:
            stamp = _parse_iso_ms(bar.get("t"))
            if stamp is not None:
                rows.append([stamp // 1000, bar.get("o"), bar.get("h"), bar.get("l"), bar.get("c"), bar.get("v") or 0])
        if not rows:
            raise ToolError("NO_DATA", f"Alpaca sin velas para {ticker} {timeframe}")
        return _candles_payload(ticker, timeframe, f"alpaca:{alpaca.feed}", rows[-limit:], now)

    if timeframe not in _YAHOO_INTERVALS:
        raise ToolError("BAD_TIMEFRAME", f"Yahoo no ofrece {timeframe}", allowed=list(_YAHOO_INTERVALS))
    frame = _yahoo_frame(ticker, timeframe, _yahoo_period(timeframe, limit), yahoo).tail(limit)
    epoch = frame["timestamp"].dt.epoch("s").to_list()
    rows = [[ts, o, h, lo, c, v or 0] for ts, o, h, lo, c, v in zip(
        epoch, frame["open"], frame["high"], frame["low"], frame["close"], frame["volume"], strict=True)]
    payload = _candles_payload(ticker, timeframe, "yahoo", rows, now)
    payload["note"] = "sin claves Alpaca: Yahoo"
    return payload


def stock_quote(ticker: str, *, environ: Mapping[str, str] | None = None, client: AlpacaClient | None = None,
                yahoo: YahooFetch | None = None, now: float | None = None) -> Quote:
    ticker = normalize_symbol("us", ticker)
    alpaca, owned = _alpaca(environ, client)
    if alpaca is not None:
        try:
            quote = alpaca.latest_quote(ticker)
            trade = alpaca.latest_trade(ticker)
        finally:
            if owned:
                alpaca.close()
        return Quote(symbol=ticker, bid=_positive(quote.get("bp")), ask=_positive(quote.get("ap")),
                     last=_positive(trade.get("p")),
                     timestamp_ms=_parse_iso_ms(quote.get("t")) or _parse_iso_ms(trade.get("t")),
                     source=f"alpaca:{alpaca.feed}")
    frame = _yahoo_frame(ticker, "1m", "5d", yahoo)
    last = frame.row(-1, named=True)
    stamp = last["timestamp"]
    end_ms = None
    if isinstance(stamp, datetime):
        start = stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)
        now_ms = int((time.time() if now is None else now) * 1000)
        end_ms = min(int(start.timestamp() * 1000) + 60_000, now_ms)  # fin de la vela, nunca en el futuro
    return Quote(symbol=ticker, bid=None, ask=None, last=_positive(last["close"]), timestamp_ms=end_ms,
                 source="yahoo")


# --- SQL de solo lectura sobre el Data Lake ---------------------------------------------------
def _sql_path(path: Path | str) -> str:
    return Path(path).as_posix().replace("'", "''")


def _cell(value: Any) -> Any:
    if isinstance(value, float):
        return round_sig(value, 8)
    if isinstance(value, Decimal):
        return round_sig(float(value), 8)
    if isinstance(value, datetime | date | dtime):
        return value.isoformat()
    if isinstance(value, str):
        return value if len(value) <= 200 else value[:200] + "…"
    if isinstance(value, bytes | bytearray):
        return f"<{len(value)} bytes>"
    if isinstance(value, list | tuple):
        return [_cell(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _cell(v) for k, v in value.items()}
    return value


def query(sql: str, limit: int, *, lake_root: str | Path, duckdb_path: str | Path | None = None,
          include_db: bool = False, timeout: float = QUERY_TIMEOUT_SECONDS) -> dict[str, Any]:
    """Una única consulta SELECT sobre vistas del lago (``ohlcv``, ``gold``) y, con ``include_db``,
    la base DuckDB adjunta como ``rt`` en solo lectura. Sin acceso a ficheros fuera del lago."""
    _check_limit(limit, MAX_QUERY_LIMIT)
    sql = (sql or "").strip()
    if not sql:
        raise ToolError("READ_ONLY", "solo se permite una consulta SELECT")
    lake = Path(lake_root).resolve()
    conn = duckdb.connect(":memory:")
    try:
        # UTC fijo: si no, TIMESTAMPTZ sale en la zona horaria del PC. Va con SET y no en config= porque al
        # conectar aún no está cargada la extensión ICU incluida y DuckDB intentaría descargarla (falla sin red).
        conn.execute("SET TimeZone='UTC'")
        views: list[str] = []
        for view, layer in (("ohlcv", "silver"), ("gold", "gold")):
            folder = lake / layer
            if folder.is_dir() and any(folder.rglob("*.parquet")):
                # hive_partitioning=false: los ficheros ya traen symbol/timeframe/venue con su valor
                # canónico ("BTC/USDT"); la carpeta lo guarda como "BTC-USDT" y lo sobrescribiría.
                conn.execute(f"CREATE VIEW {view} AS SELECT * FROM read_parquet("
                             f"'{_sql_path(folder)}/**/*.parquet', hive_partitioning=false, union_by_name=true)")
                views.append(view)
        warnings: list[str] = []
        attached = False
        if include_db and duckdb_path and Path(duckdb_path).is_file():
            try:
                conn.execute(f"ATTACH '{_sql_path(duckdb_path)}' AS rt (READ_ONLY)")
                attached = True
            except duckdb.Error as exc:  # p. ej. bloqueada por otro proceso en Windows
                warnings.append(f"no se pudo abrir la base DuckDB: {str(exc).splitlines()[0][:160]}")
        elif include_db:
            warnings.append("no existe la base DuckDB")
        if not views and not attached:
            raise ToolError("NO_DATA", "El Data Lake está vacío", hint="ejecuta `financia2 ingesta` primero",
                            **({"warnings": warnings} if warnings else {}))
        # Sandbox: solo el lago es legible, sin red ni extensiones nuevas, y configuración bloqueada.
        conn.execute(f"SET allowed_directories=['{_sql_path(lake)}/']")
        conn.execute("SET enable_external_access=false")
        conn.execute("SET lock_configuration=true")

        try:
            statements = conn.extract_statements(sql)
        except duckdb.Error as exc:
            raise ToolError("QUERY_ERROR", str(exc).splitlines()[0][:300]) from exc
        if (len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT
                or _DENIED_FIRST_WORD.match(sql)):
            raise ToolError("READ_ONLY", "solo se permite una consulta SELECT")
        body = re.sub(r"[;\s]+$", "", sql)

        timer = threading.Timer(timeout, conn.interrupt)
        timer.start()
        try:
            cursor = conn.execute(f"SELECT * FROM (\n{body}\n) AS q LIMIT {limit + 1}")
            cols = [d[0] for d in cursor.description]
            fetched = cursor.fetchall()
        except duckdb.InterruptException as exc:
            raise ToolError("TIMEOUT", f"La consulta superó {timeout:g} s") from exc
        except duckdb.PermissionException as exc:
            raise ToolError("FORBIDDEN", "Solo se pueden leer las vistas del Data Lake (ohlcv, gold, rt)") from exc
        except duckdb.Error as exc:
            raise ToolError("QUERY_ERROR", str(exc).splitlines()[0][:300]) from exc
        finally:
            timer.cancel()
    finally:
        conn.close()
    rows = [[_cell(v) for v in row] for row in fetched[:limit]]
    payload: dict[str, Any] = {"cols": cols, "rows": rows, "n": len(rows), "truncated": len(fetched) > limit}
    if warnings:
        payload["warnings"] = warnings
    return payload


# --- resumen multi-temporalidad (informativo) -------------------------------------------------
def _digest(candles: dict[str, Any]) -> dict[str, Any]:
    frame = pl.DataFrame(candles["rows"], schema={"ts": pl.Int64, **dict.fromkeys(
        ["open", "high", "low", "close", "volume"], pl.Float64)}, orient="row", strict=False)
    n = frame.height
    slow = min(30, n)
    fast = min(10, max(2, slow // 3))
    last = frame.with_columns(sma("close", fast).alias("f"), sma("close", slow).alias("s"),
                              atr(14).alias("atr"), rsi("close", 14).alias("rsi")).row(-1, named=True)
    first_close, close = frame["close"][0], last["close"]
    trend = "flat"
    if n >= 4 and last["f"] is not None and last["s"]:
        gap = last["f"] / last["s"] - 1
        trend = "up" if gap > 0.001 else "down" if gap < -0.001 else "flat"
    return {
        "tf": candles["tf"], "close": round_sig(close, 6),
        "ret_pct": round_sig((close / first_close - 1) * 100, 3) if first_close else None,
        "sma_fast_vs_slow": trend, "sma": [fast, slow],
        "atr_pct": round_sig(last["atr"] / close * 100, 3) if last["atr"] is not None and close else None,
        "rsi14": round_sig(last["rsi"], 3) if last["rsi"] is not None else None,
        "bars": n, "last_closed": candles["last_closed"],
    }


def summary(market: str, symbol: str, timeframes: Iterable[str], limit: int, **source: Any) -> dict[str, Any]:
    """Resumen compacto por temporalidad (p. ej. 30m de contexto + 5m de ejecución).

    Es INFORMATIVO: el intradía no está validado en este proyecto y nunca debe leerse como señal.
    ``source`` se pasa tal cual a ``crypto_ohlcv`` (exchange_id, exchange) o ``stock_ohlcv``
    (environ, client, yahoo).
    """
    _check_limit(limit, MAX_SUMMARY_LIMIT)
    tfs = list(dict.fromkeys(tf.strip() for tf in timeframes if tf and tf.strip()))
    if not tfs or len(tfs) > MAX_SUMMARY_TIMEFRAMES:
        raise ToolError("BAD_TIMEFRAME", f"Indica entre 1 y {MAX_SUMMARY_TIMEFRAMES} temporalidades (--tf)")
    if market == "crypto":
        fetch: Callable[[str], dict[str, Any]] = lambda tf: crypto_ohlcv(symbol, tf, limit, **source)  # noqa: E731
    elif market == "us":
        fetch = lambda tf: stock_ohlcv(symbol, tf, limit, **source)  # noqa: E731
    else:
        raise ToolError("BAD_MARKET", f"Mercado desconocido: {market!r} (crypto | us)")
    digests, src, note = [], None, None
    for tf in tfs:
        candles = fetch(tf)
        src, note = candles["src"], candles.get("note", note)
        digests.append(_digest(candles))
    payload: dict[str, Any] = {"informativo": True, "nota": INTRADAY_NOTE, "s": normalize_symbol(market, symbol),
                               "src": src, "tfs": digests}
    if note:
        payload["note"] = note
    return payload
