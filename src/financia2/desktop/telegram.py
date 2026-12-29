"""FinancIA2 en el celular por Telegram, solo para ver.

El bot es del propio usuario (lo crea con @BotFather). La clave se escribe en la app y se guarda en
``.env``; nunca aparece en registros, errores ni respuestas de la app. Solo se contesta al chat que
demostró conocer el código mostrado en la pantalla del computador. Ningún mensaje recibido puede
operar, pausar ni cambiar ajustes: se compara con una lista fija de consultas y el resto se ignora.

No abre puertos: es este equipo el que pregunta a ``api.telegram.org`` si hay mensajes.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import threading
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from financia2.config import PROJECT_ROOT
from financia2.dashboard import render as fmt
from financia2.dashboard.data import load_dashboard_data
from financia2.desktop import auto, portfolio
from financia2.jobs import _write_json_atomic
from financia2.ops.factory import is_locked, open_store

log = logging.getLogger("financia2.desktop")
ENV_FILE = PROJECT_ROOT / ".env"
TOKEN, CHAT = "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"
TOKEN_RE = re.compile(r"\d{6,20}:[A-Za-z0-9_-]{30,80}")
CODE_LIFE = timedelta(minutes=15)
MAX_CODE_FAILURES = 10
MAX_TEXT = 3900  # Telegram admite 4096 caracteres por mensaje
BUTTONS = {"📊 Resumen": "resumen", "📈 Señales": "senales", "💼 Carteras": "carteras",
           "📄 Dashboard completo": "dashboard"}
COMMANDS = {"resumen": "Ganancias y señales de ahora", "senales": "Cada señal con el voto del jurado",
            "carteras": "Tus carteras y el simulador", "dashboard": "El dashboard completo, para abrir aquí"}
_ICON = {"COMPRAR": "🟢", "VENDER": "🔴", "MANTENER": "🔵"}
_VERDICT = {"APRUEBA": "aprueba", "REDUCE": "reduce el tamaño", "RECHAZA": "rechaza", "VETO": "veta",
            "SIN_QUORUM": "sin votos suficientes", "NO_APLICA": "no aplica"}
_STANCE = {"A_FAVOR": "👍", "EN_CONTRA": "👎"}
_MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
_lock = threading.RLock()


class BotError(ValueError):
    """Fallo al hablar con Telegram, con un texto que se puede enseñar (nunca incluye la clave)."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class Client:
    def __init__(self, token: str, transport: httpx.BaseTransport | None = None):
        self._base, self._transport = f"https://api.telegram.org/bot{token}/", transport

    def call(self, method: str, params: Mapping[str, Any] | None = None, *, document: tuple[str, bytes] | None = None,
             wait: float = 0) -> Any:
        try:
            with httpx.Client(timeout=httpx.Timeout(20, read=wait + 20), transport=self._transport) as http:
                response = (http.post(self._base + method, data=dict(params or {}),
                                      files={"document": (*document, "text/html")}) if document
                            else http.post(self._base + method, json=dict(params or {})))
            body = response.json()
        except (httpx.HTTPError, ValueError):  # el texto original puede llevar la URL con la clave
            raise BotError("No se pudo hablar con Telegram. Revisa la conexión a Internet.") from None
        if response.status_code == 200 and body.get("ok"):
            return body["result"]
        status = response.status_code
        other = f"Telegram respondió con error {status}."
        raise BotError({401: "Telegram no reconoce la clave del bot. Cópiala otra vez desde @BotFather.",
                        404: "Telegram no reconoce la clave del bot. Cópiala otra vez desde @BotFather.",
                        403: "El bot está bloqueado en tu Telegram. Ábrelo y pulsa «Reiniciar».",
                        409: "Otro programa está usando este mismo bot.",
                        429: "Telegram pidió esperar un momento."}.get(status, other), status)


# --- clave y estado -------------------------------------------------------------------------
def credentials() -> tuple[str, str]:
    return os.environ.get(TOKEN, "").strip(), os.environ.get(CHAT, "").strip()


def _set_env(values: Mapping[str, str]) -> None:
    """Cambia solo esas líneas de ``.env`` y conserva el resto tal cual."""
    codec = {"encoding": "utf-8", "errors": "surrogateescape"}
    lines = ENV_FILE.read_text(**codec).splitlines() if ENV_FILE.exists() else []
    for name, value in values.items():
        kept = [i for i, line in enumerate(lines) if re.match(rf"\ufeff?\s*(export\s+)?{name}\s*=", line)]
        if kept:
            lines[kept[0]] = f"{name}={value}"
            lines = [line for i, line in enumerate(lines) if i not in kept[1:]]
        else:
            lines.append(f"{name}={value}")
    pending = ENV_FILE.with_name(".env.tmp")
    pending.unlink(missing_ok=True)
    with os.fdopen(os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", **codec) as handle:
        handle.write("\n".join(lines) + "\n")
    pending.replace(ENV_FILE)
    os.environ.update(values)


def _state_path(settings: Mapping[str, Any]) -> Path:
    return auto._path(settings, "telegram.json")


def _state(settings: Mapping[str, Any]) -> dict[str, Any]:
    return auto._read(_state_path(settings))


def _update(settings: Mapping[str, Any], **changes: Any) -> None:
    with _lock:
        _write_json_atomic(_state_path(settings), {**_state(settings), **changes})


def _code(state: Mapping[str, Any]) -> str | None:
    """Código de vinculación vigente, si lo hay."""
    try:
        alive = datetime.now(UTC) < datetime.fromisoformat(state["code_until"])
    except (KeyError, TypeError, ValueError):
        return None
    return state.get("code") if alive and state.get("failures", 0) < MAX_CODE_FAILURES else None


def status(settings: Mapping[str, Any]) -> dict[str, Any]:
    """Lo que ve la app. La clave no se devuelve nunca."""
    token, chat = credentials()
    state = _state(settings)
    phase = "conectado" if token and chat else "esperando" if token and _code(state) else "apagado"
    return {"phase": phase, "bot": state.get("bot"), "code": _code(state) if phase == "esperando" else None,
            "wallets": state.get("wallets", True) is True}


def connect(settings: Mapping[str, Any], token: Any) -> None:
    """Comprueba la clave, la guarda en ``.env`` y prepara el código que se escribirá en el celular."""
    token = str(token or "").strip()
    if not TOKEN_RE.fullmatch(token):
        raise ValueError("Esa clave no tiene la forma correcta. Es parecida a 123456789:ABCdef… y te la da @BotFather.")
    client = Client(token)
    bot = client.call("getMe")
    if client.call("getWebhookInfo").get("url"):
        raise ValueError("Ese bot ya lo usa otro servicio. Crea uno nuevo en @BotFather.")
    with _lock:
        _set_env({TOKEN: token, CHAT: ""})
        _write_json_atomic(_state_path(settings), {
            "bot": bot["username"], "code": f"{secrets.randbelow(10**8):08d}",
            "code_until": (datetime.now(UTC) + CODE_LIFE).isoformat(),
            "wallets": _state(settings).get("wallets", True)})


def disconnect(settings: Mapping[str, Any]) -> None:
    with _lock:
        _set_env({TOKEN: "", CHAT: ""})
        _write_json_atomic(_state_path(settings), {"wallets": _state(settings).get("wallets", True)})


def show_wallets(settings: Mapping[str, Any], active: Any) -> None:
    if not isinstance(active, bool):
        raise ValueError("Debe ser sí o no")
    _update(settings, wallets=active)


# --- contenido ------------------------------------------------------------------------------
def collect(settings: Mapping[str, Any]) -> dict[str, Any]:
    include = _state(settings).get("wallets", True) is True
    store = open_store(settings)
    try:
        signals = load_dashboard_data(store, history_limit=0)["signals"]
        wallets = portfolio.load_wallets(store, settings, set(auto.active_brokers(settings).values()))
    finally:
        store.close()
    if not include:  # las carteras anotadas a mano no salen del equipo
        wallets = [w for w in wallets if w["group"] != "propio"]
    return {"signals": signals, "wallets": wallets, "totals": portfolio.totals(wallets), "own": include,
            "updated": auto.last_run(settings).get("finished_at")}


def _when(iso: str | None) -> str:
    if not iso:
        return "sin actualizar todavía"
    local = datetime.fromisoformat(iso).astimezone()
    return f"{local.day} {_MONTHS[local.month - 1]}, {local:%H:%M}"


def _gain(value: float | None, ratio: float | None = None) -> str:
    if value is None:
        return "ganancia sin calcular (falta un precio)"
    if abs(value) < 0.005:
        return "0,00 USD"
    sign = "▲ +" if value > 0 else "▼ −"
    tail = "" if ratio is None else f" ({fmt._fmt_pct(ratio, 2, signed=True)})"
    return f"{sign}{fmt._fmt_num(abs(value))} USD{tail}"


def _money(value: float | None) -> str:
    return "—" if value is None else f"{fmt._fmt_num(value)} USD"


def _valid(signal: Mapping[str, Any]) -> str:
    return "validada" if signal.get("status") == "VALIDADA" else "solo informativa"


def _verdict(signal: Mapping[str, Any]) -> str:
    return _VERDICT.get((signal.get("jury") or {}).get("verdict"), "sin voto")


def _signal_title(signal: Mapping[str, Any]) -> str:
    action = signal.get("action")
    return f"{_ICON.get(action, '⚪')} <b>{fmt._e(signal.get('symbol'))}</b> · {fmt._e(action)}"


_WARNING = ("<i>FinancIA2 no mueve dinero real. «Solo informativa» significa que la señal no pasó la validación: "
            "no la tomes como recomendación.</i>")


def summary_text(data: Mapping[str, Any]) -> str:
    lines = [f"📊 <b>FinancIA2</b> · {_when(data['updated'])}", ""]
    for name, group in (("Mis carteras", "propio"), ("Simulador", "simulado")):
        total = data["totals"][group]
        if total["count"]:
            lines += [f"<b>{name}</b>: {_gain(total['pnl'], total['pnl_pct'])}",
                      f"Valor actual {_money(total['equity'])}", ""]
    lines.append("<b>Señales de ahora</b>")
    lines += [f"{_signal_title(s)} · {_valid(s)} · jurado: {_verdict(s)}" for s in data["signals"]]
    if not data["signals"]:
        lines.append("Aún no hay señales.")
    return "\n".join([*lines, "", _WARNING])


def signals_text(data: Mapping[str, Any]) -> str:
    lines = [f"📈 <b>Señales</b> · {_when(data['updated'])}", ""]
    for s in data["signals"]:
        lines += [_signal_title(s), f"{_valid(s).capitalize()} · precio {fmt._fmt_price(s.get('close'))} · "
                  f"tamaño sugerido {fmt._fmt_pct(s.get('suggested_fraction') or 0.0)}",
                  f"Jurado: {_verdict(s)}"]
        lines += [f"  {_STANCE.get(v.get('stance'), '➖')} {fmt._e(v.get('title'))}"
                  for v in (s.get("jury") or {}).get("votes") or []]
        lines.append("")
    if not data["signals"]:
        lines += ["Aún no hay señales.", ""]
    return "\n".join([*lines, _WARNING])


def wallets_text(data: Mapping[str, Any]) -> str:
    lines = ["💼 <b>Carteras</b>", ""]
    for w in data["wallets"]:
        kind = "" if w["group"] == "propio" else " (simulada)"
        lines += [f"<b>{fmt._e(w['name'])}</b>{kind}", f"{_gain(w['pnl'], w['pnl_pct'])} · valor {_money(w['equity'])}"]
        lines += [f"  • {fmt._e(p['asset'])}: {_money(p['value'])} · {_gain(p['pnl'], p['pnl_pct'])}"
                  for p in w["positions"]]
        lines.append("")
    if not data["wallets"]:
        lines += ["Aún no tienes carteras.", ""]
    if not data["own"]:
        lines.append("<i>Tus carteras anotadas están ocultas aquí. Puedes mostrarlas desde la app.</i>")
    return "\n".join(lines).rstrip()


def dashboard_page(data: Mapping[str, Any]) -> bytes:
    """El dashboard en un solo archivo, sin red ni JavaScript, para abrirlo en el navegador del celular."""
    groups = (("Mis carteras", data["totals"]["propio"]), ("Simulador", data["totals"]["simulado"]))
    tiles = "".join(f'<div class="tile"><span class="l">{name}</span>'
                    f'<p><strong>{_gain(t["pnl"], t["pnl_pct"])}</strong></p>'
                    f'<span class="l">Valor {_money(t["equity"])}</span></div>' for name, t in groups if t["count"])
    wallets = ""
    for w in data["wallets"]:
        rows = "".join(f'<tr><td><strong>{fmt._e(p["asset"])}</strong></td><td class="num">{_money(p["value"])}</td>'
                       f'<td class="num" style="white-space:normal">'
                       f'{_gain(p["pnl"], p["pnl_pct"])}</td></tr>' for p in w["positions"])
        table = ('<div class="table-wrap"><table><thead><tr><th scope="col">Activo</th>'
                 f'<th scope="col" class="num">Valor</th><th scope="col" class="num">Ganancia</th></tr></thead>'
                 f'<tbody>{rows}</tbody></table></div>'
                 if rows else '<p class="muted small">Solo hay efectivo.</p>')
        wallets += (f'<section class="card"><h3>{fmt._e(w["name"])}</h3><p>{_gain(w["pnl"], w["pnl_pct"])} · '
                    f'valor {_money(w["equity"])}</p>{table}</section>')
    cards = "".join(fmt.render_signal_card(s, i) for i, s in enumerate(data["signals"]))
    return f"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">
<title>FinancIA2</title><style>{fmt.DASHBOARD_CSS}</style></head><body>
<div class="banner-wrap" role="note"><p class="banner">{fmt._e(fmt.PAPER_BANNER)}</p></div>
<header class="top"><h1>FinancIA2</h1><p class="muted small">Actualizado: {_when(data["updated"])}</p></header>
<main><section><h2>Resumen</h2><div class="summary">{tiles}</div></section>
<section><h2>Carteras</h2>{wallets or '<p class="empty">Aún no hay carteras.</p>'}</section>
<section><h2>Señales</h2>{cards or '<p class="empty">Aún no hay señales.</p>'}</section></main>
</body></html>""".encode()


def split_text(text: str) -> list[str]:
    """Parte por líneas (cada etiqueta HTML empieza y acaba en la misma línea)."""
    parts, current = [], ""
    for line in text.split("\n"):
        if current and len(current) + len(line) + 1 > MAX_TEXT:
            parts.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
    return [*parts, current]


# --- envío y respuesta ----------------------------------------------------------------------
def _send(client: Client, chat: str, text: str, *, silent: bool = False) -> None:
    names = list(BUTTONS)
    keyboard = {"keyboard": [[{"text": n} for n in names[i:i + 2]] for i in (0, 2)],
                "resize_keyboard": True, "is_persistent": True}
    for part in split_text(text):
        client.call("sendMessage", {"chat_id": chat, "text": part, "parse_mode": "HTML", "reply_markup": keyboard,
                                    "disable_notification": silent, "link_preview_options": {"is_disabled": True}})


def _answer(settings: Mapping[str, Any], client: Client, chat: str, asked: list[str]) -> None:
    if any(a not in COMMANDS for a in asked):
        _send(client, chat, "Usa los botones de abajo para ver tus datos. Desde aquí solo se puede mirar: "
                            "no se puede comprar, vender ni cambiar nada.")
    asked = [a for a in COMMANDS if a in asked]
    if not asked:
        return
    try:
        data = collect(settings)
    except Exception as exc:
        if not is_locked(exc):
            log.exception("No se pudo preparar la respuesta de Telegram")
        _send(client, chat, "FinancIA2 está ocupado ahora mismo. Vuelve a pedirlo en unos minutos.")
        return
    texts = {"resumen": summary_text, "senales": signals_text, "carteras": wallets_text}
    for name in asked:
        if name == "dashboard":
            client.call("sendDocument", {"chat_id": chat, "caption": "Tócalo para abrirlo en el navegador."},
                        document=("FinancIA2.html", dashboard_page(data)))
        else:
            _send(client, chat, texts[name](data))


def _asked(text: str) -> str:
    text = text.strip()
    return BUTTONS.get(text) or (text[1:].split("@")[0].split()[0].lower() if re.match(r"/\w", text) else "")


def _pair(settings: Mapping[str, Any], client: Client, chat: str, text: str) -> bool:
    """Vincula el chat si escribió el código de la pantalla. Los intentos fallidos se cuentan."""
    state = _state(settings)
    code, given = _code(state), re.sub(r"\D", "", text)
    if not code or not given:
        return False
    if not secrets.compare_digest(code, given):
        _update(settings, failures=state.get("failures", 0) + 1)
        return False
    with _lock:
        _set_env({CHAT: chat})
        _update(settings, code=None, code_until=None)
    client.call("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in COMMANDS.items()]})
    _send(client, chat, "✅ <b>Conectado.</b> Usa los botones de abajo para ver tus señales y carteras. "
                        "También te avisaré después de cada análisis.")
    return True


def poll(settings: Mapping[str, Any], *, wait: int = 0) -> bool:
    """Lee los mensajes pendientes y contesta. Devuelve ``True`` si se acaba de vincular un celular."""
    token, chat = credentials()
    if not token or not (chat or _code(_state(settings))):
        return False
    client = Client(token)
    updates = client.call("getUpdates", {"offset": _state(settings).get("offset", 0), "timeout": wait,
                                         "allowed_updates": ["message"]}, wait=wait)
    if not updates or credentials()[0] != token:  # se desconectó mientras esperaba
        return False
    # Se marcan como leídos antes de contestar: un mensaje que falle no se repite sin fin.
    _update(settings, offset=max(u["update_id"] for u in updates) + 1)
    paired, asked = False, []
    for update in updates:
        message = update.get("message") or {}
        source, text = message.get("chat") or {}, message.get("text")
        if source.get("type") != "private" or not isinstance(text, str):
            continue
        sender = str(source.get("id"))
        if not chat:
            if _pair(settings, client, sender, text):
                chat, paired = sender, True
        elif sender == chat:
            asked.append(_asked(text))
    if asked or paired:
        _answer(settings, client, chat, [*asked, "resumen"] if paired else asked)
    return paired


def notify(settings: Mapping[str, Any], result: Mapping[str, Any]) -> str:
    """Resumen tras cada análisis: suena solo si cambió alguna señal. Nunca lanza."""
    token, chat = credentials()
    if not token or not chat or result.get("busy") or "ok" not in result:
        return "disabled"
    try:
        state, client = _state(settings), Client(token)
        if not result["ok"]:
            if not state.get("failed"):  # se reintenta cada media hora: avisar una sola vez
                _send(client, chat, "⚠️ No se pudo actualizar el análisis. FinancIA2 lo volverá a intentar solo.")
                _update(settings, failed=True)
            return "sent"
        data = collect(settings)
        now = {s["symbol"]: f"{s.get('action')} ({_valid(s)})" for s in data["signals"]}
        before = state.get("last") or {}
        changes = [f"🔔 <b>{fmt._e(k)}</b>: de {fmt._e(before[k])} a {fmt._e(v)}"
                   for k, v in now.items() if k in before and before[k] != v]
        text = summary_text(data)
        _send(client, chat, "\n".join([*changes, "", text]) if changes else text, silent=not changes)
        _update(settings, last=now, failed=False)
        return "sent"
    except Exception as exc:
        log.warning("No se envió el aviso de Telegram: %s", exc if isinstance(exc, BotError) else type(exc).__name__)
        return "failed"


def send_now(settings: Mapping[str, Any]) -> None:
    token, chat = credentials()
    if not token or not chat:
        raise ValueError("Primero conecta tu Telegram")
    _send(Client(token), chat, summary_text(collect(settings)))
