"""``python -m financia2.desktop``: abre la app. ``--tarea``: un ciclo automático sin ventana."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from dotenv import load_dotenv

from financia2.config import PROJECT_ROOT, load_settings
from financia2.ops.limits import apply_thread_limits

# Igual que en la CLI: los hilos se limitan antes de importar Polars.
load_dotenv(PROJECT_ROOT / ".env")
apply_thread_limits(PROJECT_ROOT)

log = logging.getLogger("financia2.desktop")
TITLE = "FinancIA2 · Modo simulado"


def page_html() -> str:
    from financia2.dashboard.render import DASHBOARD_CSS

    html = Path(__file__).with_name("app.html").read_text(encoding="utf-8")
    return html.replace("/*DASHBOARD_CSS*/", DASHBOARD_CSS)


def _logging() -> None:
    folder = PROJECT_ROOT / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(folder / "app.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # sus URL podrían llevar datos sensibles


def prepare(settings: dict) -> None:
    from financia2.desktop import auto, portfolio
    from financia2.ops.factory import open_store
    from financia2.ops.guard import assert_paper_only

    assert_paper_only(settings)
    backup = portfolio.ensure_schema(settings, open_store)
    if backup:
        log.info("Copia de seguridad antes de añadir las carteras: %s", backup)
    auto.init_simulators(settings)


def run_task() -> int:
    from financia2.desktop import auto, telegram
    from financia2.ops.factory import is_locked

    settings = load_settings()
    config = auto.load_config(settings)
    try:  # lo que se pidió desde el celular con la app cerrada
        telegram.poll(settings)
    except telegram.BotError as exc:
        log.warning("Telegram: %s", exc)
    if not auto.due(settings, config):
        return 0
    try:
        prepare(settings)
    except Exception as exc:
        if is_locked(exc):  # la app abierta está usando la base: ella se encarga
            return 0
        raise
    result = auto.run_once(settings, log=log.info)
    telegram.notify(settings, result)
    for error in result["errors"]:
        log.warning("%s", error)
    return 0 if result["ok"] or result.get("busy") else 1


def _message(text: str) -> None:
    """Aviso visible aunque no haya consola (pythonw)."""
    log.error(text)
    if sys.platform == "win32" and not os.environ.get("CI"):
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, "FinancIA2", 0x30)
    elif sys.stderr is not None:
        print(text, file=sys.stderr)


def run_window(self_test: Path | None = None) -> int:
    from financia2.desktop.api import Api
    from financia2.ops.factory import is_locked

    try:
        import webview
    except ImportError:
        _message("Falta un componente de la app. Haz doble clic en INSTALAR_FINANCIA2.bat y vuelve a abrirla.")
        return 1
    if sys.platform == "win32":
        from webview.platforms.winforms import is_chromium

        if not is_chromium:  # el motor de reserva (Internet Explorer) no puede mostrar esta página
            _message("Falta «Microsoft Edge WebView2 Runtime» (gratis, de Microsoft; Windows 11 ya lo trae). "
                     "Instálalo desde https://developer.microsoft.com/microsoft-edge/webview2/ y abre la app otra vez.")
            return 1
    settings = load_settings()
    try:
        prepare(settings)
    except Exception as exc:
        if not is_locked(exc):
            raise
        _message("FinancIA2 está terminando otro trabajo. Espera unos minutos y vuelve a abrir la app.")
        return 1
    api = Api(settings)
    # html=…: la página se carga en memoria, sin servidor ni puertos abiertos.
    window = webview.create_window(TITLE, html=page_html(), js_api=api, width=1240, height=820,
                                   min_size=(900, 600), text_select=True)
    window.events.closed += api._stop.set
    outcome = {"code": 0}

    def on_start() -> None:
        if self_test is None:
            threading.Thread(target=api._schedule, name="planificador", daemon=True).start()
            threading.Thread(target=api._listen, name="telegram", daemon=True).start()
            return
        outcome["code"] = _self_test(window, self_test)
        window.destroy()

    webview.start(on_start)
    return outcome["code"]


def _self_test(window: object, target: Path) -> int:
    """Comprueba en una ventana real que la página habla con Python (CI). Escribe el resultado en un JSON."""
    import json
    import time

    probe = ("JSON.stringify({ready: document.body.dataset.ready || '', wallets: "
             "(S.data ? S.data.wallets.length : 0), renderer: navigator.userAgent, "
             "error: document.body.dataset.error || ''})")
    found: dict = {}
    for _ in range(60):
        time.sleep(1)
        try:
            found = json.loads(window.evaluate_js(probe) or "{}")
        except Exception as exc:
            found = {"error": repr(exc)}
        if found.get("ready") == "1":
            break
    target.write_text(json.dumps(found, ensure_ascii=False), encoding="utf-8")
    return 0 if found.get("ready") == "1" and found.get("wallets", 0) >= 2 and not found.get("error") else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="financia2.desktop")
    parser.add_argument("--tarea", action="store_true", help="Un ciclo automático sin ventana, si toca")
    parser.add_argument("--autoprueba", type=Path, metavar="JSON", help="Abre la ventana, la comprueba y sale")
    args = parser.parse_args(argv)
    _logging()
    try:
        return run_task() if args.tarea else run_window(args.autoprueba)
    except Exception as exc:
        log.exception("FinancIA2 no pudo continuar")
        if not args.tarea:
            _message(f"No se pudo abrir FinancIA2: {exc}\n\nEl detalle quedó en logs\\app.log.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
