"""Perfilado reproducible del pipeline de señales (sin red).

Mide por etapa con datos sintéticos deterministas del tamaño real (2500 velas diarias, como
``fetch_market_data``): preparación/validación, walk-forward (universo robust), señal completa
(walk-forward + riesgo bootstrap/MCMC), estudio multi-universo y cada familia de estrategia.

Uso:
    python scripts/perf/profile_pipeline.py                 # tabla de tiempos (mediana de N)
    python scripts/perf/profile_pipeline.py --json out.json # además guarda los resultados
    python scripts/perf/profile_pipeline.py --cprofile      # top de funciones por tiempo propio

La descarga de datos (CCXT/Yahoo) no se mide aquí: depende de la red, no del código.
"""
from __future__ import annotations

import argparse
import cProfile
import io
import json
import os
import platform
import pstats
import statistics
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from financia2.quant import risk_stats  # noqa: E402
from financia2.quant.backtest import CostModel  # noqa: E402
from financia2.quant.strategies import STRATEGIES  # noqa: E402
from financia2.quant.study import run_study  # noqa: E402
from financia2.quant.walk_forward import run_walk_forward  # noqa: E402
from financia2.signals.service import build_signal, prepare_frame  # noqa: E402

SETTINGS = {
    "trading": {"fees_bps": 10.0, "slippage_bps": 5.0},
    "risk": {"max_position_fraction": 0.10, "max_position_cvar_fraction": 0.005},
    "research": {"walk_forward_train_bars": 1000, "walk_forward_test_bars": 126, "final_test_fraction": 0.15},
}
START = datetime(2018, 1, 1, tzinfo=UTC)


def synthetic(n: int, seed: int) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    regime = np.where((np.arange(n) // 200) % 2 == 0, 0.0012, -0.0004)
    vol = 0.02 * np.exp(0.5 * np.sin(np.arange(n) / 90))
    log_ret = regime + vol * rng.standard_t(4, n) / np.sqrt(2)
    close = 100 * np.exp(np.cumsum(log_ret))
    open_ = np.concatenate(([100.0], close[:-1])) * np.exp(rng.normal(0, 0.003, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.006, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.006, n)))
    return pl.DataFrame({
        "timestamp": [START + timedelta(days=i) for i in range(n)],
        "open": open_, "high": high, "low": low, "close": close, "volume": rng.uniform(1e3, 1e4, n),
    }).with_columns(pl.col("timestamp").dt.cast_time_unit("ms"))


def timed(fn: Callable[[], object], repeat: int) -> dict[str, float]:
    fn()  # calentamiento (imports, cachés, JIT)
    runs = []
    for _ in range(repeat):
        t0 = time.perf_counter()
        fn()
        runs.append(time.perf_counter() - t0)
    return {"median_s": statistics.median(runs), "min_s": min(runs), "runs": len(runs)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bars", type=int, default=2500)
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--cprofile", action="store_true")
    ap.add_argument("--skip-study", action="store_true")
    ap.add_argument("--sin-sklearn", action="store_true",
                    help="Simular la instalación por defecto (sin el extra ml): ml_gbm no se registra")
    args = ap.parse_args()

    try:  # versiones anteriores a la optimización no tienen estos módulos
        from financia2.quant import accel, parallel

        parallel.enable()  # igual que la CLI (este script está protegido por __main__)
        backend, workers = accel.backend(), parallel.configured_workers()
    except ImportError:
        backend, workers = "python (sin optimizar)", 1
    if args.sin_sklearn:
        import dataclasses

        STRATEGIES["ml_gbm"] = dataclasses.replace(STRATEGIES["ml_gbm"], optional_module="sklearn_no_instalado")

    raw = synthetic(args.bars, 7)
    ref = synthetic(args.bars, 11)
    now = START + timedelta(days=args.bars + 1)
    frame = prepare_frame(raw, "1d", now)
    costs = CostModel(10.0, 5.0)
    data = frame.with_columns(ref.get_column("close").alias("ref_close"))
    closes = frame["close"].to_numpy()
    asset_returns = closes[1:] / closes[:-1] - 1.0

    def signal() -> object:
        return build_signal(frame, symbol="BTC/USDT", asset_class="crypto", timeframe="1d",
                            settings=SETTINGS, now=now, reference=ref)

    stages: dict[str, Callable[[], object]] = {
        "preparar_y_validar": lambda: prepare_frame(raw, "1d", now),
        "walk_forward_robust": lambda: run_walk_forward(data, bars_per_year=365, costs=costs, train_bars=1000,
                                                        test_bars=126, holdout_fraction=0.15),
        "riesgo_bootstrap": lambda: risk_stats.risk_profile(asset_returns, bars_per_year=365, method="bootstrap"),
        "riesgo_mcmc": lambda: risk_stats.risk_profile(asset_returns, bars_per_year=365, method="mcmc"),
        "senal_completa": signal,
    }
    if not args.skip_study:
        stages["estudio_4_universos"] = lambda: run_study(
            {"BTC/USD": frame, "ETH/USD": prepare_frame(synthetic(args.bars, 3), "1d", now)},
            asset_class_of=lambda s: "crypto", bars_per_year_of=lambda s: 365, costs=costs,
            train_bars=1000, test_bars=126, holdout_fraction=0.15)
    for name, spec in STRATEGIES.items():
        if spec.available(data):
            params = list(spec.candidates()) or [{}]
            stages[f"familia:{name}"] = (lambda s=spec, ps=params: [s.bias(data, p) for p in ps])

    results = {}
    for name, fn in stages.items():
        results[name] = timed(fn, 1 if name.startswith("estudio") else args.repeat)
        print(f"{name:32s} {results[name]['median_s'] * 1000:10.1f} ms", flush=True)

    meta = {
        "python": sys.version.split()[0], "numpy": np.__version__, "polars": pl.__version__,
        "machine": platform.machine(), "processor": platform.processor() or platform.platform(),
        "cpu_count": os.cpu_count(), "bars": args.bars, "repeat": args.repeat, "backend": backend,
        "workers": workers, "sklearn": not args.sin_sklearn,
        "timestamp_utc": datetime.now(UTC).isoformat(),
    }
    if args.json:
        args.json.write_text(json.dumps({"meta": meta, "stages": results}, indent=2), encoding="utf-8")

    if args.cprofile:
        prof = cProfile.Profile()
        prof.enable()
        signal()
        prof.disable()
        out = io.StringIO()
        pstats.Stats(prof, stream=out).sort_stats("tottime").print_stats(25)
        print(out.getvalue())


if __name__ == "__main__":
    main()
