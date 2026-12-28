"""Bot de Telegram de solo lectura: vinculación, privacidad de la clave y contenido."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime

import httpx
import pytest
from test_desktop import ready, settings, store  # noqa: F401  (fixtures)

from financia2 import jobs
from financia2.desktop import __main__ as main
from financia2.desktop import auto, portfolio, telegram
from financia2.desktop.api import Api

KEY = "123456789:" + "A" * 35


class FakeTelegram:
    def __init__(self):
        self.calls, self.inbox, self.fail = [], [], {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.telegram.org"
        method = request.url.path.rsplit("/", 1)[1]
        raw = request.read()
        is_json = request.headers["content-type"] == "application/json"
        self.calls.append((method, json.loads(raw) if is_json else raw))
        if method in self.fail:
            return httpx.Response(self.fail[method], json={"ok": False, "description": KEY})
        result = {"getMe": {"username": "mi_bot"}, "getWebhookInfo": {"url": ""}}.get(method, True)
        if method == "getUpdates":
            offset = self.calls[-1][1]["offset"]
            result = [u for u in self.inbox if u["update_id"] >= offset]
        return httpx.Response(200, json={"ok": True, "result": result})

    def write(self, text, chat=7, kind="private"):
        self.inbox.append({"update_id": len(self.inbox) + 1, "message": {"chat": {"id": chat, "type": kind},
                                                                         "text": text}})

    def sent(self, chat=None):
        return [p["text"] for m, p in self.calls if m == "sendMessage" and chat in (None, p["chat_id"])]


@pytest.fixture()
def bot(monkeypatch, tmp_path):
    fake, original = FakeTelegram(), telegram.Client
    monkeypatch.setattr(telegram, "Client", lambda token: original(token, httpx.MockTransport(fake)))
    monkeypatch.setattr(telegram, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv(telegram.TOKEN, "")
    monkeypatch.setenv(telegram.CHAT, "")
    return fake


@pytest.fixture()
def paired(ready, bot):  # noqa: F811
    telegram.connect(ready, KEY)
    bot.write(telegram.status(ready)["code"])
    assert telegram.poll(ready) is True
    bot.calls.clear()
    return ready


def _signal(store, symbol="BTC/USDT", action="COMPRAR", status="VALIDADA", minute=0):  # noqa: F811
    stamp = datetime(2026, 12, 1, 0, minute, tzinfo=UTC)
    report = {"symbol": symbol, "timeframe": "1d", "action": action, "status": status, "close": 100.0,
              "suggested_fraction": 0.04, "jury": {"verdict": "REDUCE", "votes": [
                  {"title": "Riesgo", "stance": "EN_CONTRA"}, {"title": "Tendencia", "stance": "A_FAVOR"}]}}
    store.execute("""INSERT INTO quant.signals (signal_id, symbol, asset_class, timeframe, bar_timestamp, action,
        direction, strategy, validated, close, report_json, created_at)
        VALUES (?, ?, 'crypto', '1d', ?, ?, 'x', 's', true, 100, ?, ?)""",
                  [f"{symbol}{minute}", symbol, stamp, action, json.dumps(report), stamp])


# --- clave y vinculación --------------------------------------------------------------------
def test_connect_saves_the_key_only_in_env_and_keeps_other_lines(ready, bot):  # noqa: F811
    telegram.ENV_FILE.write_text("# nota ñ\nBINANCE_API_KEY=abc\nTELEGRAM_BOT_TOKEN=\nOTRA=1\n", encoding="utf-8")
    api = Api(ready)
    out = api.telegram_conectar(KEY)
    assert out["ok"] and out["telegram"]["phase"] == "esperando" and len(out["telegram"]["code"]) == 8
    assert telegram.ENV_FILE.read_text(encoding="utf-8") == (
        f"# nota ñ\nBINANCE_API_KEY=abc\nTELEGRAM_BOT_TOKEN={KEY}\nOTRA=1\nTELEGRAM_CHAT_ID=\n")
    assert KEY not in json.dumps(api.estado()) and KEY not in json.dumps(out)
    assert KEY not in telegram._state_path(ready).read_text(encoding="utf-8")


@pytest.mark.parametrize("bad", ["", None, "hola", KEY + "\nLIVE_TRADING=true", "12:abc"])
def test_malformed_keys_never_reach_telegram_or_env(ready, bot, bad):  # noqa: F811
    assert Api(ready).telegram_conectar(bad)["ok"] is False
    assert bot.calls == [] and not telegram.ENV_FILE.exists()


def test_rejected_key_is_not_saved_and_not_leaked(ready, bot, caplog):  # noqa: F811
    bot.fail["getMe"] = 401
    out = Api(ready).telegram_conectar(KEY)
    assert out["ok"] is False and "BotFather" in out["error"]
    assert KEY not in out["error"] + caplog.text and not telegram.ENV_FILE.exists()


def test_network_errors_do_not_leak_the_key():
    def down(request):
        raise httpx.ConnectError(f"no route to {request.url}")
    with pytest.raises(telegram.BotError) as err:
        telegram.Client(KEY, httpx.MockTransport(down)).call("getMe")
    assert KEY not in str(err.value) and err.value.__cause__ is None and err.value.__suppress_context__


def test_only_the_code_links_a_phone(ready, bot):  # noqa: F811
    telegram.connect(ready, KEY)
    code = telegram.status(ready)["code"]
    bot.write("/start", chat=5)
    bot.write("00000000" if code != "00000000" else "11111111", chat=5)
    bot.write(code, chat=-9, kind="group")
    assert telegram.poll(ready) is False and bot.sent() == [] and telegram.credentials()[1] == ""
    bot.write(f"/start {code}", chat=7)
    assert telegram.poll(ready) is True
    assert telegram.credentials()[1] == "7" and telegram.status(ready)["phase"] == "conectado"
    assert "Conectado" in bot.sent("7")[0] and "FinancIA2" in bot.sent("7")[1]


def test_code_stops_working_after_too_many_guesses(ready, bot):  # noqa: F811
    telegram.connect(ready, KEY)
    code = telegram.status(ready)["code"]
    for _ in range(telegram.MAX_CODE_FAILURES):
        bot.write(code[:-1], chat=5)
    bot.write(code, chat=5)
    assert telegram.poll(ready) is False
    assert telegram.status(ready)["phase"] == "apagado"


def test_disconnect_forgets_key_and_chat(paired, bot):
    assert Api(paired).telegram_desconectar()["ok"]
    assert telegram.credentials() == ("", "") and KEY not in telegram.ENV_FILE.read_text(encoding="utf-8")
    assert telegram.poll(paired) is False and telegram.notify(paired, {"ok": True}) == "disabled"
    assert bot.calls == []


# --- respuestas -----------------------------------------------------------------------------
def test_strangers_and_groups_get_nothing(paired, bot):
    bot.write("/resumen", chat=99)
    bot.write("/resumen", chat=7, kind="group")
    telegram.poll(paired)
    assert [m for m, _ in bot.calls] == ["getUpdates"]


def test_buttons_answer_once_and_messages_are_not_repeated(paired, bot, store):  # noqa: F811
    _signal(store)
    store.close()
    for text in ("📊 Resumen", "/resumen", "📈 Señales", "💼 Carteras", "📄 Dashboard completo"):
        bot.write(text)
    telegram.poll(paired)
    texts = bot.sent("7")
    assert len(texts) == 3
    assert "BTC/USDT" in texts[0] and "reduce el tamaño" in texts[0]
    assert "👎 Riesgo" in texts[1] and "4,0 %" in texts[1]
    assert "Simulador cripto" in texts[2]
    document = next(p for m, p in bot.calls if m == "sendDocument")
    assert b"FinancIA2.html" in document and b"Simulador cripto" in document and b"BTC/USDT" in document
    bot.calls.clear()
    telegram.poll(paired)
    assert bot.sent() == []


def test_orders_by_message_do_nothing(paired, bot, monkeypatch):
    for name in ("run_once", "simulate_orders", "save_config"):
        monkeypatch.setattr(auto, name, lambda *a, **k: pytest.fail("Telegram es solo para ver"))
    for text in ("comprar BTC", "/pausar", "/order BTC/USDT buy"):
        bot.write(text)
    telegram.poll(paired)
    assert len(bot.sent()) == 1 and "solo se puede mirar" in bot.sent()[0]


def test_own_wallets_can_be_hidden(paired, bot, store):  # noqa: F811
    portfolio.save_wallet(store, "Mi <b>Binance", [{"market": "crypto", "asset": "BTC", "qty": 2, "avg_price": 100}])
    portfolio.save_prices(store, {("crypto", "BTC"): (150.0, "t")}, datetime.now(UTC))
    store.close()
    data = telegram.collect(paired)
    assert "▲ +100,00 USD (+50,00 %)" in telegram.summary_text(data)
    assert "Mi &lt;b&gt;Binance" in telegram.wallets_text(data)
    assert b"Mi &lt;b&gt;Binance" in telegram.dashboard_page(data)
    telegram.show_wallets(paired, False)
    hidden = telegram.collect(paired)
    everything = (telegram.summary_text(hidden) + telegram.wallets_text(hidden)
                  + telegram.dashboard_page(hidden).decode())
    assert "Binance" not in everything and "100,00 USD (" not in everything


def test_unknown_gain_is_not_shown_as_zero(paired, store):  # noqa: F811
    portfolio.save_wallet(store, "Sin precio", [{"market": "crypto", "asset": "SOL", "qty": 2, "avg_price": 10}])
    store.close()
    assert "sin calcular" in telegram.wallets_text(telegram.collect(paired))


def test_long_messages_are_split_without_breaking_lines():
    lines = [f"<b>{i}</b> " + "x" * 80 for i in range(200)]
    parts = telegram.split_text("\n".join(lines))
    assert len(parts) > 1 and all(len(p) <= telegram.MAX_TEXT for p in parts) and "\n".join(parts).split("\n") == lines


# --- avisos ---------------------------------------------------------------------------------
def test_notice_rings_only_when_a_signal_changes(paired, bot, store):  # noqa: F811
    def silent():
        return [p["disable_notification"] for m, p in bot.calls if m == "sendMessage"]
    _signal(store, action="NO OPERAR")
    assert telegram.notify(paired, {"ok": True}) == "sent"
    assert telegram.notify(paired, {"ok": True}) == "sent"
    _signal(store, action="COMPRAR", minute=5)
    telegram.notify(paired, {"ok": True})
    assert silent() == [True, True, False]
    assert "de NO OPERAR (validada) a COMPRAR (validada)" in bot.sent()[-1]


def test_failure_is_reported_once_and_never_raises(paired, bot):
    for _ in range(3):
        telegram.notify(paired, {"ok": False})
    assert len(bot.sent()) == 1
    assert telegram.notify(paired, {"ok": False, "busy": True}) == "disabled"
    bot.fail["sendMessage"] = 500
    assert telegram.notify(paired, {"ok": True}) == "failed"


def test_background_task_answers_even_when_no_analysis_is_due(paired, bot, monkeypatch):
    jobs._write_json_atomic(auto._path(paired, "app_ultima_ejecucion.json"),
                            {"ok": True, "finished_at": datetime.now(UTC).isoformat()})
    monkeypatch.setattr(main, "load_settings", lambda: paired)
    bot.write("/senales")
    assert main.run_task() == 0 and len(bot.sent()) == 1
    bot.fail["getUpdates"] = 409
    assert main.run_task() == 0


def test_listener_shows_the_problem_and_recovers(paired, bot, monkeypatch):
    api, seen = Api(paired), []

    def wait(seconds):
        seen.append((seconds, api._bot_error))
        bot.fail.clear()
        return len(seen) >= 2 and api._stop.set()
    bot.fail["getUpdates"] = 401
    monkeypatch.setattr(api._stop, "wait", wait)
    api._listen()
    assert "BotFather" in seen[0][1] and seen[0][0] == 30 and seen[1][1] is None


def test_env_file_is_private(ready, bot):  # noqa: F811
    telegram.connect(ready, KEY)
    if os.name == "posix":
        assert telegram.ENV_FILE.stat().st_mode & 0o077 == 0
