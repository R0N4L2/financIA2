"""Jurados deterministas (basados en reglas). Funcionan sin Internet, sin GPU y sin claves.

Cada jurado:
- es independiente (no ve los votos de los demás) y no guarda estado entre señales;
- declara en ``needs`` los únicos campos que recibe (ver :mod:`financia2.jury.context`);
- vota A_FAVOR / EN_CONTRA / ABSTENCION con una confianza en [0, 1] y una justificación breve;
- se abstiene cuando le faltan datos (el agregador exige quórum, así que faltar datos no aprueba nada).

Pregunta que vota cada jurado: «¿conviene abrir o mantener esta posición con el tamaño sugerido?».
Los umbrales son prudentes a propósito: el jurado solo puede mantener o reducir el tamaño.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from financia2.jury.contracts import ENTRY_ACTIONS, Stance, Vote


def _num(pack: Mapping[str, Any], key: str) -> float | None:
    value = pack.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _sentence(parts: list[str]) -> str:
    text = "; ".join(parts)
    return (text[:1].upper() + text[1:] + ".") if text else ""


def _clip(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


class _BaseJuror:
    name = ""
    title = ""
    persona = ""
    needs: tuple[str, ...] = ()

    def _vote(self, stance: Stance, confidence: float, rationale: str, **evidence: Any) -> Vote:
        return Vote(self.name, stance, round(_clip(confidence), 4), rationale, evidence)

    def _abstain(self, rationale: str, **evidence: Any) -> Vote:
        return self._vote(Stance.ABSTENCION, 0.0, rationale, **evidence)


class TrendJuror(_BaseJuror):
    """Analista de tendencia y momentum: precio frente a medias, cruce de medias y MACD."""

    name = "tendencia"
    title = "Analista de tendencia"
    persona = ("Eres analista técnico de tendencia y momentum. Valoras si la tendencia de medio y largo "
               "plazo y el momentum acompañan a una posición larga.")
    needs = ("action", "close", "ema_20", "ema_50", "sma_200", "macd", "macd_signal", "rsi_14")

    def vote(self, pack: Mapping[str, Any]) -> Vote:
        close, rsi = _num(pack, "close"), _num(pack, "rsi_14")
        checks = {
            "precio_sobre_sma200": (close, _num(pack, "sma_200")),
            "ema20_sobre_ema50": (_num(pack, "ema_20"), _num(pack, "ema_50")),
            "macd_sobre_senal": (_num(pack, "macd"), _num(pack, "macd_signal")),
        }
        signs = {k: (1 if a > b else -1) for k, (a, b) in checks.items() if a is not None and b is not None}
        if len(signs) < 2:
            return self._abstain("Faltan indicadores para juzgar la tendencia.", disponibles=len(signs))
        score = sum(signs.values())
        if score == 0:
            return self._abstain("Indicadores de tendencia mixtos.", **signs)
        confidence = 0.35 + 0.2 * abs(score)  # 3 de 3 coinciden -> 0,95
        stance = Stance.A_FAVOR if score > 0 else Stance.EN_CONTRA
        favorable = sum(1 for s in signs.values() if s > 0)
        rationale = f"{favorable} de {len(signs)} indicadores de tendencia son alcistas."
        if stance is Stance.A_FAVOR and rsi is not None and rsi >= 75:
            confidence -= 0.25
            rationale += f" RSI {rsi:.0f}: sobrecompra, entrada tardía."
        return self._vote(stance, confidence, rationale, puntuacion=score, rsi_14=rsi, **signs)


class StatisticianJuror(_BaseJuror):
    """Estadístico: robustez fuera de muestra, pruebas múltiples y comparación con el benchmark."""

    name = "estadistico"
    title = "Estadístico de validación"
    persona = ("Eres un estadístico cuantitativo escéptico. Juzgas si la evidencia fuera de muestra "
               "(walk-forward y holdout), corregida por pruebas múltiples, justifica operar.")
    needs = ("validated", "oos_psr", "dsr", "oos_sharpe", "bench_oos_sharpe", "holdout_sharpe",
             "bench_holdout_sharpe", "oos_trades")

    MIN_TRADES = 10

    def vote(self, pack: Mapping[str, Any]) -> Vote:
        validated = pack.get("validated")
        dsr, psr = _num(pack, "dsr"), _num(pack, "oos_psr")
        evidence = {"validada": validated, "dsr": dsr, "psr_oos": psr}
        if validated is not True:
            return self._vote(Stance.EN_CONTRA, 0.9, "La estrategia no supera la validación fuera de muestra.",
                              **evidence)
        objections: list[str] = []
        oos, bench = _num(pack, "oos_sharpe"), _num(pack, "bench_oos_sharpe")
        hold, bench_hold = _num(pack, "holdout_sharpe"), _num(pack, "bench_holdout_sharpe")
        trades = _num(pack, "oos_trades")
        if oos is not None and bench is not None and oos <= bench:
            objections.append("no supera a comprar y mantener fuera de muestra")
        if hold is not None and bench_hold is not None and hold <= bench_hold:
            objections.append("no supera a comprar y mantener en el holdout")
        if trades is not None and trades < self.MIN_TRADES:
            objections.append(f"pocas operaciones fuera de muestra ({trades:.0f})")
        if dsr is None:
            objections.append("sin Sharpe deflactado")
        if objections:
            confidence = 0.5 + 0.15 * len(objections)
            return self._vote(Stance.EN_CONTRA, confidence, "Validada, pero " + "; ".join(objections) + ".",
                              **evidence, objeciones=len(objections))
        # Validated and beats the benchmark: confidence grows with the deflated Sharpe above the gate.
        confidence = 0.6 + 0.35 * _clip(((dsr or 0.9) - 0.9) / 0.1)
        return self._vote(Stance.A_FAVOR, confidence,
                          f"Validada fuera de muestra (Sharpe deflactado {dsr:.2f}) y bate al benchmark.",
                          **evidence)


class RiskJuror(_BaseJuror):
    """Gestor de riesgo: pérdida de cola de la posición, caída máxima y fiabilidad del modelo de riesgo."""

    name = "riesgo"
    title = "Gestor de riesgo"
    persona = ("Eres gestor de riesgo. Te importa la pérdida de cola (CVaR) de la posición frente al "
               "límite, la caída máxima histórica y si el modelo de riesgo es fiable.")
    needs = ("action", "suggested_fraction", "cvar_99_1d", "max_cvar_fraction", "oos_max_drawdown",
             "stop_distance", "mcmc_converged", "cvar_source")

    MAX_DRAWDOWN = 0.35  # caída OOS a partir de la cual no se recomienda la estrategia

    def vote(self, pack: Mapping[str, Any]) -> Vote:
        fraction = _num(pack, "suggested_fraction") or 0.0
        cvar, limit = _num(pack, "cvar_99_1d"), _num(pack, "max_cvar_fraction")
        drawdown = _num(pack, "oos_max_drawdown")
        if cvar is None or cvar <= 0 or limit is None or limit <= 0:
            return self._vote(Stance.EN_CONTRA, 0.9, "Sin estimación válida de riesgo de cola: falla cerrado.",
                              cvar_99_1d=cvar)
        use = fraction * cvar / limit  # fracción del presupuesto de CVaR que consume la posición
        evidence = {"uso_presupuesto_cvar": round(use, 4), "cvar_99_1d": cvar, "caida_max_oos": drawdown}
        if use > 1.0 + 1e-9:
            return self._vote(Stance.EN_CONTRA, 0.95, f"La posición consumiría {use:.0%} del límite de CVaR.",
                              **evidence)
        objections: list[str] = []
        if drawdown is not None and abs(drawdown) > self.MAX_DRAWDOWN:
            objections.append(f"caída máxima fuera de muestra de {abs(drawdown):.0%}")
        if pack.get("cvar_source") == "mcmc_posterior_p95" and pack.get("mcmc_converged") is False:
            objections.append("el modelo bayesiano de cola no convergió")
        stop = _num(pack, "stop_distance")
        if stop is not None and stop > 0.25:
            objections.append(f"el stop queda a {stop:.0%} del precio")
        if objections:
            return self._vote(Stance.EN_CONTRA, 0.55 + 0.15 * len(objections), _sentence(objections), **evidence)
        confidence = 0.6 + 0.3 * (1 - _clip(use))
        return self._vote(Stance.A_FAVOR, confidence,
                          f"Riesgo de cola dentro del límite ({use:.0%} del presupuesto de CVaR).", **evidence)


class RegimeJuror(_BaseJuror):
    """Analista de régimen: volatilidad actual frente a la histórica y mercado alcista o bajista."""

    name = "regimen"
    title = "Analista de régimen"
    persona = ("Eres analista de régimen de mercado. Comparas la volatilidad actual con la habitual, "
               "la tendencia de largo plazo y el grosor de las colas.")
    needs = ("close", "sma_200", "current_vol", "bench_oos_annual_vol", "bars_per_year", "tail_nu")

    def vote(self, pack: Mapping[str, Any]) -> Vote:
        close, sma = _num(pack, "close"), _num(pack, "sma_200")
        vol, annual, bpy = _num(pack, "current_vol"), _num(pack, "bench_oos_annual_vol"), _num(pack, "bars_per_year")
        if vol is None or annual is None or not bpy or annual <= 0:
            return self._abstain("Sin datos de volatilidad para identificar el régimen.")
        ratio = vol * math.sqrt(bpy) / annual  # >1: más volátil que lo habitual fuera de muestra
        bull = None if close is None or sma is None else close > sma
        nu = _num(pack, "tail_nu")
        evidence = {"vol_relativa": round(ratio, 3), "alcista": bull, "nu_colas": nu}
        heavy_tails = nu is not None and nu < 5
        regime = "alcista" if bull else "bajista" if bull is False else "sin tendencia clara"
        if ratio >= 1.5 or (bull is False and ratio >= 1.1):
            return self._vote(Stance.EN_CONTRA, 0.6 + 0.3 * _clip((ratio - 1.0) / 1.0),
                              f"Régimen {regime} con volatilidad {ratio:.1f}× la habitual.", **evidence)
        if bull is False:
            return self._vote(Stance.EN_CONTRA, 0.55, "Mercado por debajo de su media de 200 velas (bajista).",
                              **evidence)
        if bull is None:
            return self._abstain("Sin media de 200 velas para fijar el régimen.", **evidence)
        confidence = 0.5 + 0.3 * _clip((1.5 - ratio) / 1.0) - (0.15 if heavy_tails else 0.0)
        text = f"Régimen alcista con volatilidad {ratio:.1f}× la habitual."
        if heavy_tails:
            text += " Colas gruesas: prudencia."
        return self._vote(Stance.A_FAVOR, confidence, text, **evidence)


class DevilsAdvocateJuror(_BaseJuror):
    """Abogado del diablo: busca activamente razones para NO operar (datos, muestra, sobreajuste)."""

    name = "abogado_diablo"
    title = "Abogado del diablo"
    persona = ("Eres el abogado del diablo del comité. Tu trabajo es encontrar razones para NO operar: "
               "datos viejos o con huecos, poca muestra, sobreajuste o señales contradictorias.")
    needs = ("action", "stale", "last_bar_age_bars", "largest_gap_bars", "rows", "oos_trades",
             "effective_trials", "rsi_14", "failures_count", "strategy_prob_sharpe_pos", "strategy_sharpe_p05")

    def vote(self, pack: Mapping[str, Any]) -> Vote:
        objections: list[tuple[str, float]] = []
        if pack.get("stale") is True:
            objections.append(("datos desactualizados", 0.6))
        gap = _num(pack, "largest_gap_bars")
        if gap is not None and gap > 3:
            objections.append((f"hueco de {gap:.0f} velas en los datos", 0.2))
        rows = _num(pack, "rows")
        if rows is not None and rows < 1500:
            objections.append((f"historia corta ({rows:.0f} velas)", 0.2))
        trades = _num(pack, "oos_trades")
        if trades is not None and trades < 20:
            objections.append((f"solo {trades:.0f} operaciones fuera de muestra", 0.15))
        # The raw trial count is fixed by the strategy universe and already deflated by the DSR; only a
        # large number of *effective* (decorrelated) trials is an extra warning.
        effective = _num(pack, "effective_trials")
        if effective is not None and effective >= 20:
            objections.append((f"{effective:.0f} pruebas efectivas (riesgo de sobreajuste)", 0.1))
        prob = _num(pack, "strategy_prob_sharpe_pos")
        if prob is not None and prob < 0.8:
            objections.append((f"solo {prob:.0%} de probabilidad bootstrap de Sharpe positivo", 0.25))
        p05 = _num(pack, "strategy_sharpe_p05")
        if p05 is not None and p05 < 0:
            objections.append(("el intervalo bootstrap del Sharpe incluye valores negativos", 0.1))
        rsi = _num(pack, "rsi_14")
        if pack.get("action") in ENTRY_ACTIONS and rsi is not None and rsi >= 75:
            objections.append((f"RSI {rsi:.0f} en sobrecompra", 0.15))
        if not objections:
            return self._vote(Stance.A_FAVOR, 0.3, "No encuentro objeciones relevantes.")
        severity = sum(weight for _, weight in objections)
        top = sorted(objections, key=lambda item: -item[1])[:3]
        return self._vote(Stance.EN_CONTRA, 0.3 + severity, _sentence([text for text, _ in top]),
                          objeciones=len(objections), severidad=round(severity, 3))


DEFAULT_JURORS: tuple[type[_BaseJuror], ...] = (
    TrendJuror, StatisticianJuror, RiskJuror, RegimeJuror, DevilsAdvocateJuror,
)
JUROR_TYPES: dict[str, type[_BaseJuror]] = {cls.name: cls for cls in DEFAULT_JURORS}
