"""Multi-asset strategy study: same walk-forward gate, several strategy universes, honest reporting.

The *pre-registered* universe for live signals is ``all`` (every family). ``timing`` (the PR 3
baseline) and ``robust`` (the risk-managed additions) are ablations reported for transparency;
they are not used to pick whichever universe looks best.

Multiple testing is controlled at two levels:
1. Within a symbol: the walk-forward OOS Sharpe is deflated for the effective number of candidates.
2. Across symbols: Benjamini-Hochberg on p = 1 - DSR (false discovery rate), because testing many
   assets at a 0.90 threshold would otherwise produce false positives by chance alone.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

import polars as pl

from financia2.quant.backtest import CostModel, compute_metrics, deflated_sharpe
from financia2.quant.strategies import REFERENCE_COLUMN, UNIVERSES
from financia2.quant.walk_forward import PromotionCriteria, WalkForwardResult, run_walk_forward

PRIMARY_UNIVERSE = "all"
REFERENCE_SYMBOL = {"crypto": "BTC/USD", "equity": "SPY"}


def attach_reference(frame: pl.DataFrame, reference: pl.DataFrame | None) -> pl.DataFrame:
    """Add ``ref_close``: last reference close known at each bar's timestamp (backward as-of join).

    Bars before the reference starts get null (strategies treat that as risk-off / warm-up).
    """
    if reference is None:
        return frame
    ref = reference.sort("timestamp").select(
        pl.col("timestamp").cast(frame.schema["timestamp"]), pl.col("close").alias(REFERENCE_COLUMN)
    )
    return frame.sort("timestamp").join_asof(ref, on="timestamp", strategy="backward")


def benjamini_hochberg(pvalues: dict[str, float], q: float = 0.10) -> set[str]:
    """Keys whose hypotheses are rejected at false discovery rate ``q``."""
    items = sorted(((p, k) for k, p in pvalues.items() if math.isfinite(p)), key=lambda x: x[0])
    m = len(items)
    cutoff = 0
    for i, (p, _) in enumerate(items, start=1):
        if p <= q * i / m:
            cutoff = i
    return {k for _, k in items[:cutoff]}


def _r(value: Any, digits: int = 3) -> Any:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return None
    return round(float(value), digits) if isinstance(value, float) else value


def _summary_row(result: WalkForwardResult) -> dict[str, Any]:
    oos, bench = result.oos, result.oos_benchmark
    return {
        "validated": result.validated,
        "failures": result.failures,
        "n_trials": result.n_trials,
        "effective_trials": _r(result.effective_trials, 1),
        "oos_sharpe": _r(oos["sharpe"]),
        "oos_psr": _r(oos["psr"]),
        "oos_dsr": _r(result.deflated_sharpe_oos),
        "oos_dsr_raw_n": _r(result.deflated_sharpe_oos_raw_n),
        "oos_cagr": _r(oos["cagr"]),
        "oos_max_drawdown": _r(oos["max_drawdown"]),
        "oos_exposure": _r(oos["exposure"]),
        "oos_trades": oos["trades"],
        "bench_sharpe": _r(bench["sharpe"]),
        "bench_cagr": _r(bench["cagr"]),
        "bench_max_drawdown": _r(bench["max_drawdown"]),
        "holdout_sharpe": _r(result.holdout["sharpe"]),
        "holdout_bench_sharpe": _r(result.holdout_benchmark["sharpe"]),
        "holdout_strategy": result.selected_for_holdout,
        "most_selected": result.oos.get("most_selected"),
        "live_strategy": result.live_candidate.key,
        "oos_start_bar": result.oos_span[0],
        "oos_bars": result.oos_span[1] - result.oos_span[0],
    }


def fixed_candidates_table(result: WalkForwardResult, bars_per_year: int) -> list[dict[str, Any]]:
    """Each candidate held fixed over the same OOS span (no per-fold selection). Informative only.

    Its DSR uses every candidate's Sharpe on that span, so picking the best row of this table is
    already penalized for the number of rows.
    """
    start, end = result.oos_span
    hs = slice(result.holdout_start, None)
    trial_sharpes = []
    for c in result.candidates:
        r = c.returns[start:end]
        sd = r.std(ddof=1)
        trial_sharpes.append(float(r.mean() / sd) if sd > 0 else float("nan"))
    n_eff = max(1.0, result.effective_trials)
    rows = []
    for c in result.candidates:
        m = compute_metrics(c.returns[start:end], c.held[start:end], bars_per_year).to_dict()
        h = compute_metrics(c.returns[hs], c.held[hs], bars_per_year).to_dict()
        rows.append({
            "candidate": c.key, "family": c.spec.family,
            "oos_sharpe": _r(m["sharpe"]), "oos_psr": _r(m["psr"]),
            "oos_dsr": _r(deflated_sharpe(c.returns[start:end], trial_sharpes, n_trials=n_eff)),
            "oos_max_drawdown": _r(m["max_drawdown"]), "oos_cagr": _r(m["cagr"]),
            "oos_exposure": _r(m["exposure"]), "oos_trades": m["trades"],
            "holdout_sharpe": _r(h["sharpe"]),
        })
    return sorted(rows, key=lambda row: -(row["oos_sharpe"] if row["oos_sharpe"] is not None else -9))


def run_study(
    frames: dict[str, pl.DataFrame],
    *,
    asset_class_of: Callable[[str], str],
    bars_per_year_of: Callable[[str], int],
    costs: CostModel,
    train_bars: int,
    test_bars: int,
    holdout_fraction: float,
    universes: tuple[str, ...] = ("timing", "robust", "all"),
    max_bars: int | None = None,
    fdr_q: float = 0.10,
) -> dict[str, Any]:
    """Run every universe on every symbol. ``frames`` must already be validated OHLCV."""
    criteria = PromotionCriteria()
    out: dict[str, Any] = {
        "settings": {"train_bars": train_bars, "test_bars": test_bars, "holdout_fraction": holdout_fraction,
                     "costs_bps": costs.fees_bps + costs.slippage_bps, "max_bars": max_bars,
                     "primary_universe": PRIMARY_UNIVERSE, "fdr_q": fdr_q,
                     "criteria": criteria.__dict__,
                     "universes": {u: UNIVERSES[u] for u in universes}},
        "symbols": {},
    }
    for symbol, raw in frames.items():
        asset_class = asset_class_of(symbol)
        bpy = bars_per_year_of(symbol)
        group = "crypto" if asset_class == "crypto" else "equity"
        ref_symbol = REFERENCE_SYMBOL[group]
        frame = raw.sort("timestamp")
        if max_bars:
            frame = frame.tail(max_bars)
        frame = attach_reference(frame, frames.get(ref_symbol))
        entry: dict[str, Any] = {"asset_class": asset_class, "bars": frame.height,
                                 "start": str(frame["timestamp"][0]), "end": str(frame["timestamp"][-1]),
                                 "reference": ref_symbol if REFERENCE_COLUMN in frame.columns else None,
                                 "universes": {}}
        try:
            for universe in universes:
                result = run_walk_forward(
                    frame, bars_per_year=bpy, costs=costs, train_bars=train_bars, test_bars=test_bars,
                    holdout_fraction=holdout_fraction, strategies=UNIVERSES[universe], criteria=criteria,
                )
                entry["universes"][universe] = _summary_row(result)
                if universe == PRIMARY_UNIVERSE:
                    entry["fixed_candidates"] = fixed_candidates_table(result, bpy)
                    s, e = result.oos_span
                    entry["oos_window"] = {"start": str(frame["timestamp"][s]),
                                           "end": str(frame["timestamp"][e - 1])}
        except ValueError as exc:  # not enough history for this configuration
            entry["error"] = str(exc)
        out["symbols"][symbol] = entry

    pvalues = {}
    for symbol, entry in out["symbols"].items():
        row = entry.get("universes", {}).get(PRIMARY_UNIVERSE)
        if row and row["oos_dsr"] is not None:
            pvalues[symbol] = 1.0 - row["oos_dsr"]
    discoveries = benjamini_hochberg(pvalues, fdr_q)
    out["cross_asset"] = {
        "tested": len(pvalues),
        "expected_false_positives_at_0_90": round(0.10 * len(pvalues), 2),
        "bh_discoveries": sorted(discoveries),
        "validated_primary": sorted(s for s, e in out["symbols"].items()
                                    if e.get("universes", {}).get(PRIMARY_UNIVERSE, {}).get("validated")),
    }
    return out


def study_markdown(study: dict[str, Any]) -> str:
    """Compact human-readable summary (Spanish) of a study."""
    lines = ["# Estudio de estrategias (walk-forward + holdout + DSR)", ""]
    st = study["settings"]
    lines.append(f"Train {st['train_bars']} / test {st['test_bars']} velas, holdout {st['holdout_fraction']:.0%}, "
                 f"costes {st['costs_bps']:.0f} pb por unidad de rotación, "
                 f"universo principal `{st['primary_universe']}`"
                 + (f", últimas {st['max_bars']} velas" if st.get("max_bars") else ", historia completa") + ".")
    lines += ["", "| Símbolo | Universo | Sharpe OOS | B&H | PSR | DSR | N/N_ef | MaxDD | MaxDD B&H | Holdout | "
              "Exp. | Ops | Validada |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for symbol, e in study["symbols"].items():
        if "error" in e:
            lines.append(f"| {symbol} | — | {e['error']} |||||||||||")
            continue
        for universe, r in e["universes"].items():
            lines.append(
                f"| {symbol} | {universe} | {r['oos_sharpe']} | {r['bench_sharpe']} | {r['oos_psr']} | "
                f"{r['oos_dsr']} | "
                f"{r['n_trials']}/{r['effective_trials']} | {r['oos_max_drawdown']} | {r['bench_max_drawdown']} | "
                f"{r['holdout_sharpe']} | {r['oos_exposure']} | {r['oos_trades']} | "
                f"{'SÍ' if r['validated'] else 'no'} |")
    ca = study["cross_asset"]
    lines += ["", f"Activos evaluados: {ca['tested']}. Falsos positivos esperados por azar con umbral 0,90: "
              f"{ca['expected_false_positives_at_0_90']}. Validadas (universo principal): "
              f"{', '.join(ca['validated_primary']) or 'ninguna'}. Supervivientes Benjamini-Hochberg: "
              f"{', '.join(ca['bh_discoveries']) or 'ninguno'}.", ""]
    lines += ["## Mejores candidatos fijos por activo (informativo, sin selección por fold)", ""]
    for symbol, e in study["symbols"].items():
        rows = e.get("fixed_candidates", [])[:3]
        if rows:
            best = "; ".join(f"{r['candidate']} SR {r['oos_sharpe']} DSR {r['oos_dsr']} DD {r['oos_max_drawdown']}"
                             for r in rows)
            lines.append(f"- **{symbol}**: {best}")
    return "\n".join(lines) + "\n"
