"""End-to-end signal pipeline: market data -> Bronze/Silver -> walk-forward -> signal -> DuckDB/Gold.

Signals are research output for paper trading. They never place orders; the Paper Broker and
the deterministic Risk Engine remain the only path to a (simulated) fill.
"""
from __future__ import annotations

import json
import math
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import numpy as np
import polars as pl

from financia2.data.contracts import validate_ohlcv
from financia2.data.lake import MedallionLake
from financia2.data.quality import TIMEFRAME_SECONDS, drop_incomplete_last_bar, quality_report, reconcile_ohlc_rounding
from financia2.quant.backtest import CostModel
from financia2.quant.experiment_registry import ExperimentRegistry
from financia2.quant.indicators import add_indicator_snapshot
from financia2.quant.strategies import UNIVERSES
from financia2.quant.study import REFERENCE_SYMBOL, attach_reference
from financia2.quant.walk_forward import DEFAULT_UNIVERSE, PromotionCriteria, run_walk_forward
from financia2.storage.duckdb_store import DuckDBStore

ACTIONS = {
    (False, True): "COMPRAR",
    (True, True): "MANTENER",
    (True, False): "VENDER",
    (False, False): "NO OPERAR",
}
DIRECTIONS = {1: "CALL (alcista)", -1: "PUT (bajista)", 0: "NEUTRAL"}


def asset_class_for(symbol: str, settings: dict[str, Any]) -> str:
    if "/" in symbol:
        return "crypto"
    if symbol in settings.get("market_data", {}).get("etf_watchlist", []):
        return "etf"
    return "stock"


def bars_per_year_for(asset_class: str, settings: dict[str, Any]) -> int:
    research = settings.get("research", {})
    if asset_class == "crypto":
        return int(research.get("default_bars_per_year_crypto", 365))
    return int(research.get("default_bars_per_year_equity_daily", 252))


def reference_symbol_for(symbol: str, asset_class: str) -> str:
    """Market used as risk-off reference: BTC in the same quote currency for crypto, SPY otherwise."""
    if asset_class == "crypto":
        quote = symbol.split("/", 1)[1] if "/" in symbol else "USD"
        return f"BTC/{quote}"
    return REFERENCE_SYMBOL["equity"]


def fetch_market_data(
    symbol: str, *, asset_class: str, timeframe: str, settings: dict[str, Any], bars: int = 2500,
) -> tuple[pl.DataFrame, str, str]:
    """Return (frame, source, venue). Public, read-only market data."""
    if asset_class == "crypto":
        from financia2.data.providers.ccxt_provider import CCXTMarketDataProvider

        venue = expected_venue(asset_class, settings)
        frame = CCXTMarketDataProvider(venue).fetch_ohlcv_history(symbol, timeframe, bars=bars)
        return frame, "ccxt", venue
    from financia2.data.providers.yahoo_provider import YahooMarketDataProvider

    if timeframe != "1d":
        raise ValueError("Yahoo Finance pipeline supports 1d bars only")
    years = math.ceil(bars / 252)
    # Yahoo only accepts fixed periods; take the smallest that covers the request, then trim.
    period = next((f"{y}y" for y in (2, 5, 10) if years <= y), "max")
    frame = YahooMarketDataProvider().fetch_ohlcv(symbol, period=period, interval="1d", adjusted=True)
    return frame.sort("timestamp").tail(bars), "yahoo", "yahoo"


def expected_venue(asset_class: str, settings: dict[str, Any]) -> str:
    if asset_class == "crypto":
        return settings["market_data"].get("default_crypto_exchange", "binance")
    return "yahoo"


def load_from_lake(
    lake: MedallionLake, symbol: str, *, asset_class: str, timeframe: str, settings: dict[str, Any],
) -> tuple[pl.DataFrame, str, str]:
    """Return (frame, source, venue) from Silver. Prefers the configured venue; if the series only exists
    under one other venue (e.g. a local CSV import) that one is used; several candidates is an error,
    because mixing venues would splice two different price series."""
    venues = lake.silver_venues(asset_class=asset_class, symbol=symbol, timeframe=timeframe)
    preferred = expected_venue(asset_class, settings)
    if preferred in venues:
        venue = preferred
    elif len(venues) == 1:
        venue = venues[0]
    elif not venues:
        raise FileNotFoundError(f"Sin datos en el Data Lake para {symbol} {timeframe}: ejecuta antes la ingesta")
    else:
        raise ValueError(f"{symbol}: varias fuentes en el Data Lake ({', '.join(venues)}) y ninguna es "
                         f"'{preferred}'; elige el exchange con --exchange")
    frame = lake.read_silver_ohlcv(asset_class=asset_class, symbol=symbol, timeframe=timeframe, venue=venue)
    return frame, "lake", venue


def prepare_frame(frame: pl.DataFrame, timeframe: str, now: datetime | None = None) -> pl.DataFrame:
    clean = reconcile_ohlc_rounding(frame)
    clean = drop_incomplete_last_bar(clean, timeframe, now)
    return validate_ohlcv(clean)


def _round(value: float | None, digits: int = 6) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(float(value), digits)


@dataclass
class SignalReport:
    data: dict[str, Any]

    def __getitem__(self, key: str) -> Any:
        return self.data[key]


def build_signal(
    frame: pl.DataFrame, *, symbol: str, asset_class: str, timeframe: str, settings: dict[str, Any],
    now: datetime | None = None, train_bars: int | None = None, test_bars: int | None = None,
    reference: pl.DataFrame | None = None,
) -> SignalReport:
    """``reference``: optional validated OHLCV of the risk-off reference market (see
    :func:`reference_symbol_for`). Without it, families that need it are skipped."""
    research = settings.get("research", {})
    trading = settings.get("trading", {})
    risk = settings.get("risk", {})
    bpy = bars_per_year_for(asset_class, settings)
    costs = CostModel(float(trading.get("fees_bps", 10.0)), float(trading.get("slippage_bps", 5.0)))
    universe_name = str(research.get("strategy_universe", DEFAULT_UNIVERSE))
    if universe_name not in UNIVERSES:
        raise ValueError(f"research.strategy_universe desconocido: {universe_name}")
    data = attach_reference(frame.sort("timestamp"), reference)
    result = run_walk_forward(
        data, bars_per_year=bpy, costs=costs, strategies=UNIVERSES[universe_name],
        train_bars=int(train_bars or research.get("walk_forward_train_bars", 1000)),
        test_bars=int(test_bars or research.get("walk_forward_test_bars", 126)),
        holdout_fraction=float(research.get("final_test_fraction", 0.15)),
        criteria=PromotionCriteria(),
    )

    live = result.live_candidate
    raw_bias = live.bias if live.bias is not None else live.spec.bias(data, live.params)  # no recompute
    bias = np.clip(np.asarray(raw_bias, dtype=np.float64), -1.0, 1.0)
    now_bias, prev_bias = float(bias[-1]), float(bias[-2])
    action = ACTIONS[(prev_bias > 0, now_bias > 0)]
    # Target exposure in [0, 1] (long-only). Timing rules give 0/1; managed families give steps.
    target_exposure = max(0.0, now_bias)
    if live.spec.family == "robust":
        direction = DIRECTIONS[1 if now_bias > 0 else -1]  # flat in a managed family = bearish
    else:
        direction = DIRECTIONS[int(np.sign(now_bias))]

    snap = add_indicator_snapshot(data).row(-1, named=True)
    close = float(snap["close"])
    atr = snap["atr_14"]
    stop = close - 2 * atr if atr else None
    fraction = 0.0
    if result.validated and action in {"COMPRAR", "MANTENER"} and atr:
        risk_per_trade = 0.01  # 1% of equity lost if the 2-ATR stop is hit
        fraction = min(float(risk.get("max_position_fraction", 0.10)), risk_per_trade / (2 * atr / close))
        fraction *= target_exposure

    # Tail risk (paper research only; the Risk Engine still validates every order).
    # - strategy_oos: stationary bootstrap of the walk-forward OOS net returns (honest CIs).
    # - asset: bootstrap + Bayesian Student-t on close-to-close returns, scaled by the current EWMA
    #   vol. Sizing uses the asset's 1-day 99% CVaR per unit notional: the strategy's OOS series
    #   mixes flat (zero-return) bars that dilute the tail and break the EWMA/Student-t model.
    from financia2.quant.risk_stats import risk_profile

    closes = data["close"].to_numpy().astype(np.float64)[-3001:]
    asset_risk = risk_profile(closes[1:] / closes[:-1] - 1.0, bars_per_year=bpy, method="both")
    max_cvar = float(risk.get("max_position_cvar_fraction", 0.005))
    cvar_used = asset_risk["cvar_99_1d_for_sizing"]
    # Estimates are per bar. For intraday bars scale to one day (square-root-of-time: an
    # approximation that ignores intraday autocorrelation); daily or longer bars are used as is.
    bar_seconds = TIMEFRAME_SECONDS.get(timeframe, 86_400)
    if cvar_used is not None and bar_seconds < 86_400:
        cvar_used = cvar_used * math.sqrt(86_400 / bar_seconds)
    cvar_cap = max_cvar / cvar_used if cvar_used and cvar_used > 0 else None
    risk_section = {
        "strategy_oos": risk_profile(result.oos_returns if result.oos_returns is not None else [],
                                     bars_per_year=bpy, method="bootstrap"),
        "asset": asset_risk,
        "max_position_cvar_fraction": max_cvar,
        "cvar_99_1d_used": cvar_used,
        "cvar_source": asset_risk["cvar_source"],
        "fraction_cap_from_cvar": _round(cvar_cap, 4),
        "fraction_before_cvar_cap": round(fraction, 4),
    }
    if cvar_cap is not None:
        fraction = min(fraction, math.floor(cvar_cap * 10_000) / 10_000)  # rounding never exceeds the cap
    elif fraction > 0:
        risk_section["warning"] = "CVaR no disponible: solo aplica max_position_fraction"

    quality = quality_report(data, timeframe, now=now)
    report = {
        "symbol": symbol,
        "asset_class": asset_class,
        "timeframe": timeframe,
        "bar_timestamp": str(data["timestamp"][-1]),
        "valid_for": "apertura de la próxima vela",
        "action": action,
        "direction": direction,
        "target_exposure": round(target_exposure, 4),
        "previous_exposure": round(max(0.0, prev_bias), 4),
        "strategy_universe": universe_name,
        "status": "VALIDADA" if result.validated else "SOLO INFORMATIVA",
        "strategy": live.key,
        "strategy_label": live.spec.label,
        "close": _round(close),
        "stop_price": _round(stop),
        "suggested_fraction": round(fraction, 4),
        "risk": risk_section,
        "indicators": {k: _round(snap[k], 4) for k in ("ema_20", "ema_50", "sma_200", "rsi_14", "atr_14",
                                                       "macd", "macd_signal")},
        "data_quality": quality.to_dict(),
        "costs": {"fees_bps": costs.fees_bps, "slippage_bps": costs.slippage_bps},
        "bars_per_year": bpy,
        "validation": result.summary(),
        "generated_at_utc": (now or datetime.now(UTC)).astimezone(UTC).isoformat(),
        "paper_only": True,
    }
    if quality.stale:
        report["status"] = "SOLO INFORMATIVA"
        report["suggested_fraction"] = 0.0
        report["validation"]["failures"].append("Datos desactualizados")
    # Jury of decision agents: independent jurors vote; it can only keep or reduce the size. The
    # deterministic Risk Engine still validates every paper order afterwards.
    from financia2.jury import apply_jury

    apply_jury(report, settings, now=now)
    return SignalReport(report)


def persist_signal(report: SignalReport, store: DuckDBStore, lake: MedallionLake) -> str:
    r = report.data
    registry = ExperimentRegistry(store)
    experiment_id = registry.register(
        f"walk_forward:{r['symbol']}:{r['timeframe']}",
        {"costs": r["costs"], "bars_per_year": r["bars_per_year"], "n_trials": r["validation"]["n_trials"]},
        strategy_id=r["strategy"], dataset_version=f"{r['symbol']}@{r['bar_timestamp']}",
    )
    registry.finish(experiment_id, {"oos": r["validation"]["oos"], "holdout": r["validation"]["holdout"]},
                    status="COMPLETED" if r["validation"]["validated"] else "REJECTED")
    signal_id = str(uuid.uuid4())
    store.execute(
        """INSERT INTO quant.signals (signal_id, experiment_id, symbol, asset_class, timeframe, bar_timestamp,
               action, direction, strategy, validated, close, stop_price, suggested_fraction, report_json)
           VALUES (?, ?, ?, ?, ?, CAST(? AS TIMESTAMPTZ), ?, ?, ?, ?, ?, ?, ?, ?)""",
        [signal_id, experiment_id, r["symbol"], r["asset_class"], r["timeframe"], r["bar_timestamp"],
         r["action"], r["direction"], r["strategy"], r["status"] == "VALIDADA", r["close"], r["stop_price"],
         r["suggested_fraction"], json.dumps(r, default=str)],
    )
    lake.write_gold(
        pl.DataFrame([{k: r[k] for k in ("symbol", "timeframe", "bar_timestamp", "action", "direction",
                                         "status", "strategy", "close", "stop_price", "suggested_fraction")}
                      | {"signal_id": signal_id, "report_json": json.dumps(r, default=str)}]),
        dataset="signals", partition=r["symbol"].replace("/", "-"),
    )
    from financia2.jury.audit import persist_jury

    persist_jury(r, signal_id, store)
    return signal_id


def ingest(raw: pl.DataFrame, clean: pl.DataFrame, lake: MedallionLake, *, symbol: str, asset_class: str,
           timeframe: str, source: str, venue: str) -> None:
    """Bronze keeps the provider payload as received; Silver keeps only validated, closed bars."""
    payload = raw.with_columns(
        pl.col("timestamp").cast(pl.String), pl.lit(symbol).alias("symbol"),
        pl.lit(timeframe).alias("timeframe"), pl.lit(venue).alias("venue"),
    )
    lake.write_bronze_json(source, payload.to_dicts())
    lake.write_silver_ohlcv(clean, asset_class=asset_class, symbol=symbol, timeframe=timeframe,
                            venue=venue, source=source)
