"""Jurado de agentes de decisión: jurados, arnés efímero, agregador, auditoría e integración."""
import copy
import json
import random
import threading
import time
from pathlib import Path

import pytest

from financia2.config import load_settings
from financia2.jury import apply_jury, deliberate
from financia2.jury.aggregate import AggregationRules, aggregate
from financia2.jury.context import FIELDS, build_pack, measure_pack
from financia2.jury.contracts import JurorRun, Stance, VerdictKind, Vote
from financia2.jury.harness import HarnessLimits, JuryHarness
from financia2.jury.jurors import (
    DEFAULT_JURORS,
    DevilsAdvocateJuror,
    RegimeJuror,
    RiskJuror,
    StatisticianJuror,
    TrendJuror,
)

FIXTURE = Path(__file__).parent / "fixtures" / "signal_report_sample.json"


@pytest.fixture
def report() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def settings() -> dict:
    return load_settings()


def entry_report(report: dict, **changes) -> dict:
    """Informe que propone entrar: validado, datos frescos, COMPRAR con tamaño 5 %."""
    r = copy.deepcopy(report)
    r.update(action="COMPRAR", status="VALIDADA", suggested_fraction=0.05)
    r["validation"].update(validated=True, deflated_sharpe_oos=0.97)
    r["validation"]["oos"].update(sharpe=1.2, psr=0.97, trades=40, max_drawdown=-0.15)
    r["validation"]["holdout"].update(sharpe=1.0)
    r["data_quality"].update(stale=False, last_bar_age_bars=0.2)
    r["indicators"].update(ema_20=110.0, ema_50=105.0, sma_200=95.0, macd=1.0, macd_signal=0.5, rsi_14=60.0)
    r["close"] = 112.0
    r["risk"]["strategy_oos"]["bootstrap"]["metrics"].update(prob_sharpe_positive=0.95)
    r["risk"]["strategy_oos"]["bootstrap"]["metrics"]["sharpe"]["p05"] = 0.2
    for key, value in changes.items():
        r[key] = value
    return r


def run(juror: str, stance: Stance, confidence: float) -> JurorRun:
    return JurorRun(Vote(juror, stance, confidence, "x"), 10, 4, 2, 0.1, "ok")


# ---------- Contexto mínimo ----------

def test_every_juror_pack_fits_budget_and_only_declared_fields(report):
    budget = HarnessLimits().max_context_tokens
    for cls in DEFAULT_JURORS:
        assert set(cls.needs) <= set(FIELDS), cls.name
        pack = build_pack(report, cls.needs)
        assert list(pack) == list(cls.needs)
        chars, tokens = measure_pack(pack)
        assert tokens <= budget / 2, (cls.name, tokens)  # margen amplio sobre el presupuesto
        assert chars < 600


def test_pack_is_read_only_and_never_carries_nested_or_secret_data(report):
    pack = build_pack(report, TrendJuror.needs)
    with pytest.raises(TypeError):
        pack["close"] = 1  # type: ignore[index]
    with pytest.raises(KeyError):
        build_pack(report, ("equity",))
    assert all(not isinstance(v, (dict, list)) for v in pack.values())


def test_pack_survives_missing_fields():
    pack = build_pack({}, StatisticianJuror.needs)
    assert all(v is None for v in pack.values())


# ---------- Jurados ----------

def test_trend_juror(report):
    bull = TrendJuror().vote(build_pack(entry_report(report), TrendJuror.needs))
    assert bull.stance is Stance.A_FAVOR and bull.confidence >= 0.9
    bear_report = entry_report(report, close=80.0)
    bear_report["indicators"].update(ema_20=90.0, ema_50=95.0, macd=-1.0)
    bear = TrendJuror().vote(build_pack(bear_report, TrendJuror.needs))
    assert bear.stance is Stance.EN_CONTRA
    assert TrendJuror().vote(build_pack({}, TrendJuror.needs)).stance is Stance.ABSTENCION


def test_statistician_never_supports_an_unvalidated_strategy(report):
    vote = StatisticianJuror().vote(build_pack(report, StatisticianJuror.needs))
    assert vote.stance is Stance.EN_CONTRA and vote.confidence >= 0.8
    good = StatisticianJuror().vote(build_pack(entry_report(report), StatisticianJuror.needs))
    assert good.stance is Stance.A_FAVOR


def test_risk_juror_fails_closed_without_tail_estimate(report):
    r = entry_report(report)
    r["risk"]["cvar_99_1d_used"] = None
    vote = RiskJuror().vote(build_pack(r, RiskJuror.needs))
    assert vote.stance is Stance.EN_CONTRA and vote.confidence >= 0.8
    r["risk"]["cvar_99_1d_used"] = 0.2  # 5 % × 20 % = 1 % > límite 0,5 %
    assert RiskJuror().vote(build_pack(r, RiskJuror.needs)).confidence >= 0.9


def test_regime_and_devils_advocate(report):
    calm = RegimeJuror().vote(build_pack(entry_report(report), RegimeJuror.needs))
    assert calm.stance in {Stance.A_FAVOR, Stance.EN_CONTRA}
    stale = DevilsAdvocateJuror().vote(build_pack(report, DevilsAdvocateJuror.needs))
    assert stale.stance is Stance.EN_CONTRA and "desactualizados" in stale.rationale.lower()


def test_vote_validation():
    with pytest.raises(ValueError):
        Vote("x", Stance.A_FAVOR, 1.5, "")
    with pytest.raises(ValueError):
        Vote("x", Stance.A_FAVOR, float("nan"), "")
    assert len(Vote("x", "A_FAVOR", 0.5, "a" * 1000).rationale) == 280


# ---------- Agregador ----------

def test_exit_signals_are_never_blocked():
    runs = [run("riesgo", Stance.EN_CONTRA, 1.0)] * 5
    verdict = aggregate(runs, action="VENDER", suggested_fraction=0.0, rules=AggregationRules())
    assert verdict.kind is VerdictKind.NO_APLICA and not verdict.applies


def test_quorum_veto_approve_reduce_reject():
    rules = AggregationRules()
    two = [run("tendencia", Stance.A_FAVOR, 0.9), run("regimen", Stance.A_FAVOR, 0.9),
           run("riesgo", Stance.ABSTENCION, 0.0)]
    assert aggregate(two, action="COMPRAR", suggested_fraction=0.05, rules=rules).kind is VerdictKind.SIN_QUORUM
    favor = [run(n, Stance.A_FAVOR, 0.8) for n in ("tendencia", "estadistico", "riesgo", "regimen")]
    approve = aggregate(favor, action="COMPRAR", suggested_fraction=0.05, rules=rules)
    assert approve.kind is VerdictKind.APRUEBA and approve.fraction_after == 0.05
    veto = aggregate(favor + [run("riesgo", Stance.EN_CONTRA, 0.85)], action="COMPRAR", suggested_fraction=0.05,
                     rules=rules)
    assert veto.kind is VerdictKind.VETO and veto.veto_by == "riesgo" and veto.fraction_after == 0
    mixed = favor[:2] + [run("regimen", Stance.EN_CONTRA, 0.7), run("abogado_diablo", Stance.EN_CONTRA, 0.7)]
    reduce = aggregate(mixed, action="MANTENER", suggested_fraction=0.0333, rules=rules)
    assert reduce.kind is VerdictKind.REDUCE and reduce.fraction_after == 0.0166
    against = [run(n, Stance.EN_CONTRA, 0.7) for n in ("tendencia", "regimen", "abogado_diablo")]
    assert aggregate(against, action="COMPRAR", suggested_fraction=0.05, rules=rules).kind is VerdictKind.RECHAZA


def test_jury_can_never_increase_the_size():
    rng = random.Random(7)
    names = ["tendencia", "estadistico", "riesgo", "regimen", "abogado_diablo"]
    for _ in range(2000):
        runs = [run(n, rng.choice(list(Stance)), round(rng.random(), 3)) for n in names]
        fraction = rng.choice([0.0, 0.01234, 0.05, 0.1])
        for action in ("COMPRAR", "MANTENER", "VENDER", "NO OPERAR"):
            v = aggregate(runs, action=action, suggested_fraction=fraction, rules=AggregationRules())
            assert 0 <= v.fraction_after <= fraction


@pytest.mark.parametrize("bad", [{"veto_confidence": 1.5}, {"reduce_multiplier": 2}, {"min_voters": 0},
                                 {"weights": {"riesgo": -1}}, {"approve_score": float("nan")}])
def test_config_that_could_loosen_the_jury_is_rejected(bad):
    with pytest.raises(ValueError):
        AggregationRules.from_settings(bad)


# ---------- Arnés: subir, actuar, salir ----------

class _Counting:
    created = 0
    name, title, needs = "tendencia", "t", ("close",)

    def __init__(self):
        type(self).created += 1
        self.seen = 0

    def vote(self, pack):
        self.seen += 1
        assert self.seen == 1, "una instancia nunca se reutiliza"
        return Vote(self.name, Stance.A_FAVOR, 0.5, "ok")


def test_each_juror_is_a_fresh_instance_per_signal(report):
    _Counting.created = 0
    harness = JuryHarness([_Counting])
    for _ in range(3):
        assert harness.run(report)[0].outcome == "ok"
    assert _Counting.created == 3


class _Broken:
    name, title, needs = "riesgo", "r", ("close",)

    def vote(self, pack):
        raise RuntimeError("boom")


class _Slow:
    name, title, needs = "regimen", "g", ("close",)

    def vote(self, pack):
        time.sleep(2.0)
        return Vote(self.name, Stance.A_FAVOR, 1.0, "tarde")


class _Impostor:
    name, title, needs = "estadistico", "e", ("close",)

    def vote(self, pack):
        return Vote("riesgo", Stance.A_FAVOR, 1.0, "suplanta a otro jurado")


class _Mutator:
    name, title, needs = "tendencia", "t", ("close",)

    def vote(self, pack):
        pack["close"] = 0  # el paquete es de solo lectura
        return Vote(self.name, Stance.A_FAVOR, 1.0, "")


class _Greedy:
    name, title = "abogado_diablo", "d"
    needs = tuple(FIELDS)


def test_failures_become_abstentions_and_never_approve(report):
    harness = JuryHarness([_Broken, _Slow, _Impostor, _Mutator, _Greedy],
                          HarnessLimits(max_context_tokens=120, timeout_seconds=0.3))
    start = time.monotonic()
    runs = {r.vote.juror: r for r in harness.run(entry_report(report))}
    assert time.monotonic() - start < 1.5  # no espera al jurado colgado
    assert runs["riesgo"].outcome == "error" and "boom" in runs["riesgo"].error
    assert runs["regimen"].outcome == "timeout"
    assert runs["estadistico"].outcome == "error"
    assert runs["tendencia"].outcome == "error"
    assert runs["abogado_diablo"].outcome == "contexto_excedido" and runs["abogado_diablo"].context_tokens > 120
    assert all(r.vote.stance is Stance.ABSTENCION for r in runs.values())
    verdict = aggregate(list(runs.values()), action="COMPRAR", suggested_fraction=0.05, rules=AggregationRules())
    assert verdict.kind is VerdictKind.SIN_QUORUM and verdict.fraction_after == 0


def test_jurors_run_in_parallel(report):
    barrier = threading.Barrier(2, timeout=2)

    def make(name):
        class _Waits:
            title, needs = "w", ("close",)

            def vote(self, pack):
                barrier.wait()  # solo pasa si ambos jurados están activos a la vez
                return Vote(name, Stance.A_FAVOR, 0.5, "")
        _Waits.name = name
        return _Waits

    runs = JuryHarness([make("tendencia"), make("regimen")]).run(report)
    assert [r.outcome for r in runs] == ["ok", "ok"]


# ---------- Deliberación completa ----------

def test_deliberate_is_strict_json_and_deterministic(report, settings):
    a = deliberate(entry_report(report), settings)
    b = deliberate(entry_report(report), settings)
    strip = [{k: v for k, v in vote.items() if k != "latency_ms"} for vote in a["votes"]]
    assert strip == [{k: v for k, v in vote.items() if k != "latency_ms"} for vote in b["votes"]]
    json.dumps(a, allow_nan=False)
    assert a["backend"] == "reglas" and len(a["votes"]) == 5
    assert a["context"]["max_tokens_per_juror"] <= a["context"]["budget_tokens_per_juror"]
    assert {v["juror"] for v in a["votes"]} == {cls.name for cls in DEFAULT_JURORS}


def test_apply_jury_only_reduces_and_can_be_disabled(report, settings):
    r = entry_report(report)
    apply_jury(r, settings)
    assert r["suggested_fraction"] <= 0.05 and r["jury"]["applies"]
    good = entry_report(report)
    good["risk"]["cvar_99_1d_used"] = 0.02
    apply_jury(good, settings)
    assert good["jury"]["verdict"] in {"APRUEBA", "REDUCE"}, good["jury"]
    off = entry_report(report)
    apply_jury(off, {**settings, "jury": {"enabled": False}})
    assert "jury" not in off and off["suggested_fraction"] == 0.05


def test_unknown_backend_or_member_is_rejected(report, settings):
    with pytest.raises(ValueError):
        deliberate(report, {**settings, "jury": {"backend": "magia"}})
    with pytest.raises(ValueError):
        deliberate(report, {**settings, "jury": {"members": ["oraculo"]}})


def test_claude_backend_without_authorization_falls_back_to_rules(report, settings):
    jury = {**settings["jury"], "backend": "claude", "llm": {"authorized": False}}
    section = deliberate(entry_report(report), {**settings, "jury": jury})
    assert section["backend"] == "reglas" and section["note"]


# ---------- Auditoría ----------

def test_persist_jury_to_duckdb_and_ndjson(report, settings, tmp_path):
    duckdb = pytest.importorskip("duckdb")
    assert duckdb
    from financia2.jury.audit import audit_dir, persist_jury
    from financia2.storage.duckdb_store import DuckDBStore

    store = DuckDBStore(tmp_path / "rt" / "t.duckdb", memory_limit="512MB", threads=1)
    try:
        r = apply_jury(entry_report(report), settings)
        verdict_id = persist_jury(r, "sig-1", store)
        assert store.fetchone("SELECT verdict, signal_id FROM agents.jury_verdicts")[1] == "sig-1"
        assert store.fetchone("SELECT count(*) FROM agents.jury_votes WHERE verdict_id = ?", [verdict_id])[0] == 5
        lines = next(audit_dir(store).glob("fecha=*.ndjson")).read_text(encoding="utf-8").splitlines()
        assert json.loads(lines[-1])["verdict_id"] == verdict_id
        assert persist_jury({"symbol": "X"}, "sig-2", store) is None  # informes antiguos sin jurado
    finally:
        store.close()


def test_signal_pipeline_includes_and_persists_the_jury(settings, tmp_path):
    pytest.importorskip("polars")
    from test_quant_signals import synthetic_ohlcv

    from financia2.data.lake import MedallionLake
    from financia2.signals.service import build_signal, persist_signal
    from financia2.storage.duckdb_store import DuckDBStore

    report = build_signal(synthetic_ohlcv(1500), symbol="BTC/USDT", asset_class="crypto", timeframe="1d",
                          settings=settings, train_bars=500, test_bars=120)
    jury = report["jury"]
    assert jury["verdict"] in {k.value for k in VerdictKind}
    assert report["suggested_fraction"] <= jury["fraction_before_jury"]
    store = DuckDBStore(tmp_path / "rt" / "t.duckdb", memory_limit="512MB", threads=1)
    try:
        signal_id = persist_signal(report, store, MedallionLake(tmp_path / "lake"))
        assert store.fetchone("SELECT count(*) FROM agents.jury_verdicts WHERE signal_id = ?", [signal_id])[0] == 1
    finally:
        store.close()
