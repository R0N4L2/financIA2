"""Puente entre la ventana y FinancIA2. Cada método público es invocable desde la página.

Todos devuelven ``{"ok": bool, ...}`` con mensajes en español; ninguno envía órdenes directamente ni
puede activar el trading real. DuckDB se abre solo durante cada operación.
"""

from __future__ import annotations

import functools
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from financia2.config import PROJECT_ROOT
from financia2.dashboard.data import load_dashboard_data
from financia2.dashboard.render import render_signal_card
from financia2.desktop import auto, portfolio, telegram, windows_task
from financia2.ops import audit
from financia2.ops.factory import is_locked, open_store
from financia2.ops.gate import AgentConfig, clear_halt, halt_status, set_halt
from financia2.ops.guard import live_requests

log = logging.getLogger("financia2.desktop")
PRICE_EVERY_SECONDS = 15 * 60
TICK_SECONDS = 30
BUSY = "FinancIA2 está trabajando en segundo plano; los datos se actualizarán al terminar."


def _safe(method: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    @functools.wraps(method)
    def wrapper(self: Api, *args: Any) -> dict[str, Any]:
        try:
            return {"ok": True, **(method(self, *args) or {})}
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            if is_locked(exc):
                return {"ok": False, "busy": True, "error": BUSY}
            log.exception("Error en %s", method.__name__)
            return {"ok": False, "error": "Algo falló. El detalle quedó en logs/app.log."}
    return wrapper


class Api:
    def __init__(self, settings: dict[str, Any], *, runner: Callable[..., dict[str, Any]] = auto.run_once,
                 refresher: Callable[..., list[str]] = auto.refresh_prices):
        self._settings, self._runner, self._refresher = settings, runner, refresher
        self._job_lock = threading.Lock()
        self._stop = threading.Event()
        self._job: str | None = None
        self._messages: list[str] = []
        self._version = 0
        self._prices_at = 0.0
        self._task_installed: bool | None = None
        self._bot_error: str | None = None

    # --- lectura -------------------------------------------------------------------------
    @_safe
    def progreso(self) -> dict[str, Any]:
        """Estado ligero para sondeo frecuente (no abre la base)."""
        finished = auto.last_run(self._settings).get("finished_at")
        return {"job": self._job, "messages": self._messages[-6:], "version": f"{self._version}|{finished}"}

    @_safe
    def estado(self) -> dict[str, Any]:
        settings = self._settings
        config = auto.load_config(settings)
        cfg = AgentConfig.from_settings(settings)
        brokers = auto.active_brokers(settings)
        store = open_store(settings)
        try:
            data = load_dashboard_data(store, history_limit=0)
            wallets = portfolio.load_wallets(store, settings, set(brokers.values()))
            portfolio.attach_history(store, wallets)
        finally:
            store.close()
        signals = [{**{k: s.get(k) for k in ("symbol", "action", "direction", "status", "close", "strategy_label",
                                             "bar_timestamp", "created_at", "suggested_fraction")},
                    "jury": (s.get("jury") or {}).get("verdict"), "html": render_signal_card(s, i)}
                   for i, s in enumerate(data["signals"])]
        planned = auto.next_run(settings, config) if config["enabled"] else None
        if self._task_installed is None:
            self._task_installed = windows_task.installed()
        return {"signals": signals, "wallets": wallets, "totals": portfolio.totals(wallets),
                "config": config, "symbols": auto.available_symbols(settings), "hours": list(auto.HOURS),
                "last_run": auto.last_run(settings), "next_run": planned.isoformat() if planned else None,
                "halt": halt_status(cfg), "live_blocked": live_requests(settings),
                "task": {"supported": windows_task.supported(), "installed": self._task_installed},
                "brokers": brokers, "telegram": {**telegram.status(settings), "error": self._bot_error}}

    # --- trabajos en segundo plano ----------------------------------------------------------
    def _start(self, name: str, work: Callable[[], Any]) -> bool:
        if not self._job_lock.acquire(blocking=False):
            return False
        self._job, self._messages = name, []

        def body() -> None:
            try:
                work()
            except Exception as exc:
                if not is_locked(exc):
                    log.exception("Falló el trabajo %s", name)
                self._messages.append(BUSY if is_locked(exc) else "No se pudo completar. Detalle en logs/app.log.")
            finally:
                self._version += 1
                self._job = None
                self._job_lock.release()

        threading.Thread(target=body, name=name, daemon=True).start()
        return True

    def _refresh(self) -> None:
        self._prices_at = time.monotonic()
        errors = self._refresher(self._settings)
        self._messages += [f"Sin precio nuevo · {e}" for e in errors[:3]]

    def _run(self) -> None:
        result = self._runner(self._settings, log=self._messages.append)
        telegram.notify(self._settings, result or {})
        self._prices_at = time.monotonic()

    @_safe
    def analizar(self) -> dict[str, Any]:
        return {"started": self._start("analisis", self._run)}

    @_safe
    def actualizar_precios(self) -> dict[str, Any]:
        return {"started": self._start("precios", self._refresh)}

    def _tick(self) -> None:
        """Un paso del planificador interno (mientras la app está abierta)."""
        config = auto.load_config(self._settings)
        if auto.due(self._settings, config):
            self._start("analisis", self._run)
        elif config["enabled"] and time.monotonic() - self._prices_at >= PRICE_EVERY_SECONDS:
            self._start("precios", self._refresh)

    def _schedule(self) -> None:
        self._prices_at = -PRICE_EVERY_SECONDS
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:
                log.exception("Falló el planificador")
            self._stop.wait(TICK_SECONDS)

    def _listen(self) -> None:
        """Contesta los mensajes de Telegram mientras la app está abierta."""
        while not self._stop.is_set():
            pause, error = 2.0, None
            try:
                if telegram.poll(self._settings, wait=25):
                    self._version += 1
            except telegram.BotError as exc:
                pause, error = 30.0, str(exc)
            except Exception:
                log.exception("Falló la escucha de Telegram")
                pause = 60.0
            if error != self._bot_error:
                self._bot_error = error
                self._version += 1
            self._stop.wait(pause)

    # --- cambios pedidos por el usuario ---------------------------------------------------------
    @_safe
    def guardar_cartera(self, data: dict[str, Any]) -> dict[str, Any]:
        store = open_store(self._settings)
        try:
            wallet_id = portfolio.save_wallet(store, data.get("name"), data.get("holdings"), data.get("id") or None)
        finally:
            store.close()
        self._version += 1
        self._start("precios", self._refresh)
        return {"id": wallet_id}

    @_safe
    def quitar_cartera(self, wallet_id: str) -> dict[str, Any]:
        store = open_store(self._settings)
        try:
            portfolio.archive_wallet(store, str(wallet_id))
        finally:
            store.close()
        self._version += 1
        return {}

    @_safe
    def guardar_ajustes(self, changes: dict[str, Any]) -> dict[str, Any]:
        config = auto.save_config(self._settings, changes)
        self._version += 1
        return {"config": config}

    @_safe
    def tarea_windows(self, active: bool) -> dict[str, Any]:
        """Crea o quita la tarea programada; solo se llama cuando el usuario pulsa el interruptor."""
        windows_task.install(PROJECT_ROOT) if active is True else windows_task.remove()
        self._task_installed = windows_task.installed()
        self._version += 1
        return {"installed": self._task_installed}

    @_safe
    def pausar(self) -> dict[str, Any]:
        cfg = AgentConfig.from_settings(self._settings)
        audit.append(cfg.trades_log, "halt", set_halt(cfg, "Pausa pedida desde la app"))
        self._version += 1
        return {}

    @_safe
    def reanudar(self) -> dict[str, Any]:
        cfg = AgentConfig.from_settings(self._settings)
        audit.append(cfg.trades_log, "resume", {"was_halted": clear_halt(cfg)})
        self._version += 1
        return {}

    @_safe
    def telegram_conectar(self, token: str) -> dict[str, Any]:
        telegram.connect(self._settings, token)
        self._bot_error = None
        self._version += 1
        return {"telegram": telegram.status(self._settings)}

    @_safe
    def telegram_desconectar(self) -> dict[str, Any]:
        telegram.disconnect(self._settings)
        self._version += 1
        return {}

    @_safe
    def telegram_carteras(self, active: bool) -> dict[str, Any]:
        telegram.show_wallets(self._settings, active)
        self._version += 1
        return {}

    @_safe
    def telegram_probar(self) -> dict[str, Any]:
        telegram.send_now(self._settings)
        return {}
