"""Batch jobs shared by the CLI and the container services (ingest, signals, dashboard, scheduler).

DuckDB allows a single writer process, so the work is split on purpose:
- ingest   downloads public market data into the Parquet lake (Bronze/Silver). It never opens DuckDB.
- signals  reads Silver, runs the walk-forward signal engine, writes DuckDB + Gold and renders the dashboard.
           It needs no network, so the container runs it fully offline.
- the dashboard is a static file; serving it never touches DuckDB.
"""
from __future__ import annotations

import io
import json
import os
import signal
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import polars as pl

from financia2.data.lake import MedallionLake
from financia2.signals import service
from financia2.storage.duckdb_store import DuckDBStore

TASKS = ("ingesta", "senales")
# A run in progress is considered hung after this long (a full watchlist normally takes minutes).
MAX_RUN_MINUTES = 120
# Extra time allowed past the scheduled next run before the healthcheck fails.
GRACE_MINUTES = 30


@dataclass
class JobResult:
    ok: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return bool(self.errors)


def resolve_symbols(symbols: list[str] | None, settings: dict[str, Any]) -> list[str]:
    """Explicit symbols win; otherwise the same default watchlist slice the CLI always used."""
    cleaned = [s for raw in (symbols or []) for s in raw.split() if s]
    if cleaned:
        return cleaned
    md = settings["market_data"]
    return md.get("crypto_watchlist", [])[:2] + md.get("etf_watchlist", [])[:1]


def apply_exchange(settings: dict[str, Any], exchange: str | None) -> None:
    if exchange and exchange.strip():
        settings["market_data"]["default_crypto_exchange"] = exchange.strip()


def read_csv_ohlcv(path: str | Path) -> pl.DataFrame:
    raw = pl.read_csv(path, try_parse_dates=True)
    if "timestamp" not in raw.columns:
        raise ValueError("El CSV necesita las columnas timestamp, open, high, low, close, volume")
    if raw.schema["timestamp"] == pl.String:
        raw = raw.with_columns(pl.col("timestamp").str.to_datetime(time_zone="UTC"))
    elif isinstance(raw.schema["timestamp"], pl.Datetime) and raw.schema["timestamp"].time_zone is None:
        raw = raw.with_columns(pl.col("timestamp").dt.replace_time_zone("UTC"))
    return raw


def run_ingest(
    settings: dict[str, Any], symbols: list[str], *, timeframe: str = "1d", bars: int = 2500,
    csv: Path | None = None, venue: str = "local", log: Callable[[str], None] = print,
) -> JobResult:
    """Download (or import a local CSV) into Bronze NDJSON + Silver Parquet. Never opens DuckDB."""
    if csv and len(symbols) != 1:
        raise ValueError("--csv requiere exactamente un símbolo")
    lake = MedallionLake(settings["storage"]["lake_root"])
    result = JobResult()
    for symbol in symbols:
        asset_class = service.asset_class_for(symbol, settings)
        try:
            if csv:
                raw, source, used_venue = read_csv_ohlcv(csv), "csv", venue
            else:
                raw, source, used_venue = service.fetch_market_data(
                    symbol, asset_class=asset_class, timeframe=timeframe, settings=settings, bars=bars)
            clean = service.prepare_frame(raw, timeframe)
            service.ingest(raw, clean, lake, symbol=symbol, asset_class=asset_class, timeframe=timeframe,
                           source=source, venue=used_venue)
            result.ok += 1
            log(f"{symbol}: {clean.height} velas cerradas guardadas (fuente {source}, venue {used_venue}, "
                f"última {clean['timestamp'].max()})")
        except Exception as exc:  # one bad symbol must not hide the others
            result.errors.append(f"{symbol}: {exc}")
            log(f"{symbol}: ERROR {exc}")
    return result


def run_signals(
    settings: dict[str, Any], symbols: list[str], *, timeframe: str = "1d", bars: int = 2500,
    source: str = "descarga", csv: Path | None = None, save: bool = True,
    on_report: Callable[[dict[str, Any]], None] | None = None, log: Callable[[str], None] = print,
) -> JobResult:
    """Build validated signals. source='lake' reads Silver only (offline); 'descarga' fetches and ingests."""
    if source not in {"descarga", "lake"}:
        raise ValueError("fuente debe ser 'descarga' o 'lake'")
    if csv and len(symbols) != 1:
        raise ValueError("--csv requiere exactamente un símbolo")
    storage = settings["storage"]
    lake = MedallionLake(storage["lake_root"])
    store = (DuckDBStore(storage["duckdb_path"], storage["duckdb_memory_limit"], storage["duckdb_threads"])
             if save else None)
    result = JobResult()
    references: dict[str, pl.DataFrame | None] = {}

    def reference_for(symbol: str, asset_class: str, clean: pl.DataFrame) -> pl.DataFrame | None:
        """Risk-off reference market (BTC for crypto, SPY otherwise), fetched once per run.

        Without it the families that need it are skipped; the signal still works."""
        ref_symbol = service.reference_symbol_for(symbol, asset_class)
        if ref_symbol == symbol:
            return clean
        if csv:
            return None
        if ref_symbol not in references:
            ref_class = service.asset_class_for(ref_symbol, settings)
            try:
                if source == "lake":
                    ref_raw, _, _ = service.load_from_lake(lake, ref_symbol, asset_class=ref_class,
                                                           timeframe=timeframe, settings=settings)
                else:
                    ref_raw, _, _ = service.fetch_market_data(ref_symbol, asset_class=ref_class,
                                                              timeframe=timeframe, settings=settings, bars=bars)
                references[ref_symbol] = service.prepare_frame(ref_raw, timeframe)
            except Exception as exc:
                log(f"Sin mercado de referencia {ref_symbol}: {exc}")
                references[ref_symbol] = None
        return references[ref_symbol]

    try:
        for symbol in symbols:
            asset_class = service.asset_class_for(symbol, settings)
            try:
                fresh = True
                if csv:
                    raw, src, venue = read_csv_ohlcv(csv), "csv", "local"
                elif source == "lake":
                    raw, src, venue = service.load_from_lake(lake, symbol, asset_class=asset_class,
                                                             timeframe=timeframe, settings=settings)
                    fresh = False  # already in the lake: do not write it again
                else:
                    raw, src, venue = service.fetch_market_data(
                        symbol, asset_class=asset_class, timeframe=timeframe, settings=settings, bars=bars)
                clean = service.prepare_frame(raw, timeframe)
                report = service.build_signal(clean, symbol=symbol, asset_class=asset_class,
                                              timeframe=timeframe, settings=settings,
                                              reference=reference_for(symbol, asset_class, clean))
                if store is not None:
                    if fresh:
                        service.ingest(raw, clean, lake, symbol=symbol, asset_class=asset_class,
                                       timeframe=timeframe, source=src, venue=venue)
                    service.persist_signal(report, store, lake)
                result.ok += 1
                if on_report:
                    on_report(report.data)
            except Exception as exc:  # one bad symbol must not hide the others
                result.errors.append(f"{symbol}: {exc}")
                log(f"{symbol}: ERROR {exc}")
    finally:
        if store is not None:
            store.close()
    return result


def render_dashboard(settings: dict[str, Any], target: Path) -> tuple[Path, int]:
    """Render the static dashboard atomically (readers never see a half-written file)."""
    from financia2.dashboard.data import load_dashboard_data
    from financia2.dashboard.render import render_html

    storage = settings["storage"]
    store = DuckDBStore(storage["duckdb_path"], storage["duckdb_memory_limit"], storage["duckdb_threads"])
    try:
        data = load_dashboard_data(store, account_id=settings["trading"].get("default_account", "primary-paper"))
    finally:
        store.close()
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    pending = target.with_name(f".{target.name}.tmp")
    pending.write_text(render_html(data), encoding="utf-8")
    pending.replace(target)
    return target, len(data["signals"])


# --------------------------------------------------------------------------- scheduler + heartbeat

def heartbeat_path(settings: dict[str, Any], task: str) -> Path:
    return Path(settings["storage"]["runtime_root"]) / "jobs" / f"{task}.json"


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(f".{path.name}.tmp")
    pending.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    pending.replace(path)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def check_heartbeat(path: Path, now: datetime | None = None) -> tuple[bool, str]:
    """Healthy while the last run finished without errors and the next one is not overdue,
    or while a run in progress is younger than MAX_RUN_MINUTES."""
    now = now or datetime.now(UTC)
    if not path.exists():
        return False, "sin latido: el ciclo aún no ha empezado"
    try:
        beat = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"latido ilegible: {exc}"
    state = beat.get("state")
    if state == "running":
        started = datetime.fromisoformat(beat["started_at"])
        if now - started > timedelta(minutes=MAX_RUN_MINUTES):
            return False, f"ejecución colgada desde {beat['started_at']}"
        return True, f"en ejecución desde {beat['started_at']}"
    if state == "stopped":
        return False, "ciclo detenido"
    if beat.get("errors"):
        return False, f"última ejecución con errores: {'; '.join(beat['errors'])[:500]}"
    next_run = beat.get("next_run_at")
    if next_run and now > datetime.fromisoformat(next_run) + timedelta(minutes=GRACE_MINUTES):
        return False, f"ejecución atrasada (prevista {next_run})"
    return True, f"OK, última ejecución {beat.get('finished_at')}, próxima {next_run or '—'}"


def run_cycle(
    task: str, work: Callable[[], JobResult], *, beat: Path, interval_minutes: float, once: bool,
    stop: threading.Event | None = None, log: Callable[[str], None] = print,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> JobResult:
    """Run `work` now and then every `interval_minutes` until SIGTERM/SIGINT (or once).

    Errors in one run are recorded in the heartbeat (so the healthcheck turns red) but never kill the loop:
    a transient exchange outage must not stop tomorrow's run. Returns the last result.
    """
    if interval_minutes <= 0:
        raise ValueError("cada-minutos debe ser mayor que 0")
    stop = stop or threading.Event()
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
    last = JobResult()
    while not stop.is_set():
        started = clock()
        _write_json_atomic(beat, {"task": task, "state": "running", "started_at": _iso(started),
                                  "interval_minutes": interval_minutes, "pid": os.getpid()})
        try:
            last = work()
        except Exception as exc:  # defensive: work() already isolates per-symbol errors
            last = JobResult(errors=[f"{type(exc).__name__}: {exc}"])
        finished = clock()
        next_run = None if once else finished + timedelta(minutes=interval_minutes)
        _write_json_atomic(beat, {
            "task": task, "state": "idle", "started_at": _iso(started), "finished_at": _iso(finished),
            "duration_seconds": round((finished - started).total_seconds(), 1), "ok": last.ok,
            "errors": last.errors, "interval_minutes": interval_minutes,
            "next_run_at": _iso(next_run) if next_run else None,
        })
        log(f"[{task}] {last.ok} correctos, {len(last.errors)} con error"
            + (f"; próxima ejecución {_iso(next_run)}" if next_run else ""))
        if once:
            break
        stop.wait(interval_minutes * 60)
    if stop.is_set():
        try:
            data = json.loads(beat.read_text(encoding="utf-8"))
            data["state"] = "stopped"
            _write_json_atomic(beat, data)
        except (OSError, ValueError):
            pass
    return last


# --------------------------------------------------------------------------- dashboard server

PLACEHOLDER_HTML = (
    '<!DOCTYPE html><html lang="es"><head><meta charset="utf-8"><title>FinancIA2</title></head><body>'
    "<h1>FinancIA2</h1><p>El dashboard aún no se ha generado. Espera a que el servicio de señales termine su "
    "primera ejecución (unos minutos después de la primera ingesta) y recarga la página.</p></body></html>"
)


class _DashboardHandler(SimpleHTTPRequestHandler):
    """Static, read-only, no directory listings, defensive headers. GET/HEAD only."""

    def list_directory(self, path):  # noqa: D401 - stdlib signature
        self.send_error(404, "No encontrado")
        return None

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; img-src data:")
        super().end_headers()

    def send_head(self):
        # Until the signals job renders the first dashboard, answer with a friendly placeholder
        # (the web volume is mounted read-only here, so the placeholder is never written to disk).
        if self.path.split("?", 1)[0] in {"/", "/index.html"} and not Path(self.directory, "index.html").exists():
            body = PLACEHOLDER_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return io.BytesIO(body)
        return super().send_head()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        print(f"{self.address_string()} {format % args}", flush=True)


def make_dashboard_server(directory: Path, host: str = "127.0.0.1", port: int = 8050) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), partial(_DashboardHandler, directory=str(Path(directory))))
