"""Backend opcional del jurado con Claude: siempre con un cliente falso (nunca hay red en los tests)."""
from __future__ import annotations

import builtins
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from financia2.jury import deliberate, llm
from financia2.jury.contracts import Stance, Vote

AUTH = {"backend": "claude", "llm": {"authorized": True}}


class FakeClient:
    """Imita ``client.messages.parse`` y registra cada petición."""

    def __init__(self, *, stance: str = "A_FAVOR", confidence: float = 0.9, rationale: str = "Opinión del LLM.",
                 stop_reason: str = "end_turn", error: Exception | None = None):
        self.calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self.stance, self.confidence, self.rationale = stance, confidence, rationale
        self.stop_reason, self.error = stop_reason, error
        self.messages = SimpleNamespace(parse=self._parse)

    def _parse(self, **kwargs: Any) -> Any:
        with self._lock:
            self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        parsed = None
        if self.stop_reason != "refusal":
            parsed = llm.LLMVoteModel(stance=self.stance, confidence=self.confidence, rationale=self.rationale)
        usage = SimpleNamespace(input_tokens=321, output_tokens=45, cache_read_input_tokens=0)
        return SimpleNamespace(stop_reason=self.stop_reason, parsed_output=parsed, usage=usage,
                               model="claude-opus-5-5")


def rule_juror(stance: Stance, confidence: float):
    class _Rule:
        name = "estadistico"
        title = "Estadístico de validación"
        persona = "Eres un estadístico escéptico."
        needs = ("validated", "dsr")

        def vote(self, pack):
            return Vote(self.name, stance, confidence, "Voto de reglas.", {"dsr": pack.get("dsr")})

    return _Rule


def run_one(stance: Stance, confidence: float, client: FakeClient, jury: dict | None = None):
    factories, note = llm.llm_factories([rule_juror(stance, confidence)], jury or AUTH, client=client)
    assert note is None and factories is not None
    juror = factories[0]()
    vote = juror.vote({"validated": True, "dsr": 0.97})
    return juror, vote


# --- Activación (apagado por defecto) -----------------------------------------------------------

@pytest.mark.parametrize("jury", [{"backend": "claude"}, {"backend": "claude", "llm": {"authorized": "true"}},
                                  {"backend": "claude", "llm": {"authorized": False}}])
def test_not_authorized_falls_back(jury):
    factories, note = llm.llm_factories([rule_juror(Stance.A_FAVOR, 0.8)], jury, client=FakeClient())
    assert factories is None
    assert "autorización" in note


def test_sdk_missing_falls_back(monkeypatch):
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "anthropic" or name.startswith("anthropic."):
            raise ImportError("no anthropic")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    factories, note = llm.llm_factories([rule_juror(Stance.A_FAVOR, 0.8)], AUTH)
    assert factories is None
    assert "anthropic" in note


def test_no_credentials_falls_back(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "_sdk_available", lambda: True)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_IDENTITY_TOKEN",
                 "ANTHROPIC_IDENTITY_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    factories, note = llm.llm_factories([rule_juror(Stance.A_FAVOR, 0.8)], AUTH)
    assert factories is None
    assert "credenciales" in note


def test_client_is_lazy_and_shared(monkeypatch):
    monkeypatch.setattr(llm, "_sdk_available", lambda: True)
    monkeypatch.setattr(llm, "_credentials_hint", lambda: True)
    created: list[FakeClient] = []

    def new_client(settings):
        created.append(FakeClient())
        return created[-1]

    monkeypatch.setattr(llm, "_new_client", new_client)
    factories, _ = llm.llm_factories([rule_juror(Stance.A_FAVOR, 0.8)] * 4, AUTH)
    jurors = [f() for f in factories]
    assert created == []  # perezoso: no se crea hasta votar
    threads = [threading.Thread(target=j.vote, args=({"validated": True, "dsr": 0.97},)) for j in jurors]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(created) == 1 and len(created[0].calls) == 4


# --- Petición -----------------------------------------------------------------------------------

def test_request_shape_is_cacheable_and_has_no_sampling_params():
    client = FakeClient()
    juror, _ = run_one(Stance.A_FAVOR, 0.8, client)
    _, _ = run_one(Stance.A_FAVOR, 0.8, client)
    first, second = client.calls
    assert first["model"] == "claude-opus-5-5"
    assert first["max_tokens"] == 1024
    assert first["output_config"] == {"effort": "low"}
    assert first["output_format"] is llm.LLMVoteModel
    assert first["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert first["system"] == second["system"]  # texto de sistema estable byte a byte
    for forbidden in ("temperature", "top_p", "top_k", "thinking"):
        assert forbidden not in first
    content = first["messages"][0]["content"]
    assert '{"dsr":0.97,"validated":true}' in content and '"stance":"A_FAVOR"' in content
    assert juror.backend == "claude" and juror.name == "estadistico" and juror.needs == ("validated", "dsr")


def test_settings_from_config_and_timeout_below_harness():
    jury = {"timeout_seconds": 20, "llm": {"authorized": True, "model": "claude-sonnet-5-5", "effort": "medium",
                                           "max_tokens": 512, "timeout_seconds": 30}}
    s = llm.LLMSettings.from_jury(jury)
    assert (s.model, s.effort, s.max_tokens) == ("claude-sonnet-5-5", "medium", 512)
    assert s.timeout_seconds * (llm.MAX_RETRIES + 1) < 20
    with pytest.raises(ValueError):
        llm.LLMSettings.from_jury({"llm": {"effort": "ultra"}})


# --- Regla de seguridad: solo más prudente ------------------------------------------------------

def test_llm_agrees():
    juror, vote = run_one(Stance.A_FAVOR, 0.8, FakeClient(stance="A_FAVOR", confidence=0.7))
    assert vote.stance is Stance.A_FAVOR and vote.confidence == 0.7
    assert vote.backend == "claude" and juror.last_outcome == "ok" and juror.last_error is None
    ev = vote.evidence
    assert ev["voto_reglas"] == {"stance": "A_FAVOR", "confidence": 0.8}
    assert (ev["tokens_entrada"], ev["tokens_salida"], ev["tokens_cache_leidos"]) == (321, 45, 0)
    assert ev["modelo"] == "claude-opus-5-5" and ev["dsr"] == 0.97


def test_llm_cannot_upgrade_en_contra():
    juror, vote = run_one(Stance.EN_CONTRA, 0.6, FakeClient(stance="A_FAVOR", confidence=0.99, rationale="Compra."))
    assert vote.stance is Stance.EN_CONTRA and vote.confidence == 0.6
    assert vote.rationale == "Voto de reglas."
    assert vote.evidence["razon_llm"] == "Compra." and juror.last_outcome == "ok"


def test_llm_cannot_turn_abstention_into_favor():
    _, vote = run_one(Stance.ABSTENCION, 0.0, FakeClient(stance="A_FAVOR", confidence=0.9))
    assert vote.stance is Stance.ABSTENCION and vote.confidence == 0.0


def test_llm_favor_confidence_capped_by_rules():
    _, vote = run_one(Stance.A_FAVOR, 0.6, FakeClient(stance="A_FAVOR", confidence=0.95))
    assert vote.stance is Stance.A_FAVOR and vote.confidence == 0.6


@pytest.mark.parametrize("llm_stance,expected_conf", [("EN_CONTRA", 0.85), ("ABSTENCION", 0.0)])
def test_llm_more_conservative_is_accepted(llm_stance, expected_conf):
    _, vote = run_one(Stance.A_FAVOR, 0.9, FakeClient(stance=llm_stance, confidence=0.85, rationale="Prudencia."))
    assert vote.stance is Stance(llm_stance) and vote.confidence == expected_conf
    assert vote.rationale == "Prudencia."


def test_llm_en_contra_on_abstention_is_accepted():
    _, vote = run_one(Stance.ABSTENCION, 0.0, FakeClient(stance="EN_CONTRA", confidence=0.7))
    assert vote.stance is Stance.EN_CONTRA and vote.confidence == 0.7


# --- Fallos → voto de reglas --------------------------------------------------------------------

def test_exception_falls_back_to_rules():
    juror, vote = run_one(Stance.A_FAVOR, 0.8, FakeClient(error=RuntimeError("boom sk-secret")))
    assert vote.stance is Stance.A_FAVOR and vote.confidence == 0.8 and vote.rationale == "Voto de reglas."
    assert juror.last_outcome == "respaldo_reglas" and "RuntimeError" in juror.last_error
    assert "sk-secret" not in juror.last_error and vote.backend == "claude"


def test_refusal_falls_back_to_rules():
    juror, vote = run_one(Stance.EN_CONTRA, 0.7, FakeClient(stop_reason="refusal"))
    assert vote.stance is Stance.EN_CONTRA and vote.confidence == 0.7
    assert juror.last_outcome == "respaldo_reglas" and "rechaz" in juror.last_error


def test_out_of_range_confidence_falls_back():
    juror, vote = run_one(Stance.A_FAVOR, 0.8, FakeClient(confidence=1.7))
    assert vote.confidence == 0.8 and juror.last_outcome == "respaldo_reglas"


def test_sdk_typed_errors_are_described():
    anthropic = pytest.importorskip("anthropic")
    exc = anthropic.APIConnectionError(request=SimpleNamespace(url="https://x", method="POST"))
    assert llm._describe_error(exc) == "sin conexión con la API"


# --- Extremo a extremo --------------------------------------------------------------------------

REPORT = {
    "symbol": "BTC/USDT", "asset_class": "crypto", "timeframe": "1d", "action": "COMPRAR",
    "status": "OPERABLE", "close": 110.0, "stop_price": 100.0, "suggested_fraction": 0.2,
    "target_exposure": 0.2, "bars_per_year": 365,
    "indicators": {"ema_20": 108.0, "ema_50": 104.0, "sma_200": 95.0, "rsi_14": 60.0, "macd": 1.2,
                   "macd_signal": 0.8},
    "validation": {"validated": True, "failures": [], "n_trials": 12, "effective_trials": 6,
                   "deflated_sharpe_oos": 0.97,
                   "oos": {"sharpe": 1.4, "psr": 0.98, "trades": 45, "max_drawdown": 0.2, "total_return": 0.8},
                   "oos_benchmark": {"sharpe": 0.9, "total_return": 0.5, "annual_volatility": 0.6},
                   "holdout": {"sharpe": 1.1, "total_return": 0.2}, "holdout_benchmark": {"sharpe": 0.7}},
    "risk": {"cvar_99_1d_used": 0.05, "cvar_source": "bootstrap_point", "max_position_cvar_fraction": 0.02,
             "asset": {"current_vol": 0.03}},
    "data_quality": {"stale": False, "rows": 2500, "largest_gap_bars": 1, "last_bar_age_bars": 0.5},
}


def test_end_to_end_deliberation_with_fake_client(monkeypatch):
    client = FakeClient(stance="A_FAVOR", confidence=1.0, rationale="Todo bien, compra.")
    monkeypatch.setattr(llm, "_sdk_available", lambda: True)
    monkeypatch.setattr(llm, "_credentials_hint", lambda: True)
    monkeypatch.setattr(llm, "_new_client", lambda settings: client)

    rules = deliberate(REPORT, {"jury": {"backend": "reglas"}})
    claude = deliberate(REPORT, {"jury": {"backend": "claude", "llm": {"authorized": True}}})

    assert rules["backend"] == "reglas" and claude["backend"] == "claude" and "note" not in claude
    assert len(client.calls) == len(claude["votes"]) == 5
    by_rule = {v["juror"]: v for v in rules["votes"]}
    for vote in claude["votes"]:
        rule = by_rule[vote["juror"]]
        assert vote["backend"] == "claude" and vote["outcome"] == "ok"
        assert vote["stance"] == rule["stance"]  # un LLM eufórico no cambia ninguna postura
        assert vote["confidence"] <= rule["confidence"] + 1e-9
        assert vote["evidence"]["voto_reglas"]["stance"] == rule["stance"]
    assert claude["fraction_after_jury"] <= rules["fraction_after_jury"] <= REPORT["suggested_fraction"]


def test_end_to_end_without_authorization_uses_rules():
    out = deliberate(REPORT, {"jury": {"backend": "claude"}})
    assert out["backend"] == "reglas" and "autorización" in out["note"]
    assert all(v["backend"] == "reglas" for v in out["votes"])
