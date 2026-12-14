from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl

from financia2.data.contracts import validate_ohlcv


class MedallionLake:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        for layer in ("bronze", "silver", "gold"):
            (self.root / layer).mkdir(parents=True, exist_ok=True)

    def write_bronze_json(self, source: str, records: list[dict[str, Any]], as_of: datetime | None = None) -> Path:
        stamp = (as_of or datetime.now(UTC)).astimezone(UTC)
        folder = self.root / "bronze" / f"source={source}" / f"date={stamp:%Y-%m-%d}"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"ingest-{stamp:%H%M%S%f}.ndjson"
        with target.open("w", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        return target

    def write_silver_ohlcv(
        self, frame: pl.DataFrame, *, asset_class: str, symbol: str,
        timeframe: str, venue: str, source: str,
    ) -> Path:
        clean = validate_ohlcv(frame)
        if "asset_class" not in clean.columns:
            clean = clean.with_columns(pl.lit(asset_class).alias("asset_class"))
        if "symbol" not in clean.columns:
            clean = clean.with_columns(pl.lit(symbol).alias("symbol"))
        if "timeframe" not in clean.columns:
            clean = clean.with_columns(pl.lit(timeframe).alias("timeframe"))
        if "venue" not in clean.columns:
            clean = clean.with_columns(pl.lit(venue).alias("venue"))
        if "source" not in clean.columns:
            clean = clean.with_columns(pl.lit(source).alias("source"))
        clean = clean.unique(subset=["timestamp", "symbol", "timeframe", "venue"], keep="last").sort("timestamp")
        folder = (self.root / "silver" / f"asset_class={asset_class}" / f"symbol={symbol.replace('/', '-') }"
                  / f"timeframe={timeframe}" / f"venue={venue}")
        folder.mkdir(parents=True, exist_ok=True)
        # A deterministic file hash makes re-ingesting the exact same batch idempotent.
        import hashlib
        temporary = folder / ".pending.parquet"
        clean.write_parquet(temporary, compression="zstd")
        digest = hashlib.sha256(temporary.read_bytes()).hexdigest()[:16]
        target = folder / f"part-{digest}.parquet"
        temporary.replace(target)
        return target

    def write_gold(self, frame: pl.DataFrame, dataset: str, partition: str = "snapshot") -> Path:
        folder = self.root / "gold" / f"dataset={dataset}" / f"partition={partition}"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"part-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}.parquet"
        frame.write_parquet(target, compression="zstd")
        return target

    def scan_parquet(self, layer: str, pattern: str = "**/*.parquet") -> pl.LazyFrame:
        if layer not in {"silver", "gold"}:
            raise ValueError("Only silver/gold parquet scans are supported")
        paths = list((self.root / layer).glob(pattern))
        if not paths:
            raise FileNotFoundError(f"No Parquet files found under {self.root / layer}")
        return pl.scan_parquet([str(path) for path in paths])

    def silver_venues(self, *, asset_class: str, symbol: str, timeframe: str) -> list[str]:
        folder = (self.root / "silver" / f"asset_class={asset_class}" / f"symbol={symbol.replace('/', '-')}"
                  / f"timeframe={timeframe}")
        if not folder.is_dir():
            return []
        return sorted(p.name.split("=", 1)[1] for p in folder.glob("venue=*")
                      if p.is_dir() and any(p.glob("part-*.parquet")))

    def read_silver_ohlcv(self, *, asset_class: str, symbol: str, timeframe: str, venue: str) -> pl.DataFrame:
        """Merge every Silver batch of one series. On overlapping bars the most recently written batch wins,
        so a provider revision of an already-stored bar replaces the older value instead of duplicating it."""
        folder = (self.root / "silver" / f"asset_class={asset_class}" / f"symbol={symbol.replace('/', '-')}"
                  / f"timeframe={timeframe}" / f"venue={venue}")
        paths = sorted(folder.glob("part-*.parquet"), key=lambda p: (p.stat().st_mtime_ns, p.name))
        if not paths:
            raise FileNotFoundError(f"No Silver data for {symbol} {timeframe} venue={venue} under {folder}")
        frames = [pl.read_parquet(path).with_columns(pl.lit(i, dtype=pl.Int64).alias("_batch"))
                  for i, path in enumerate(paths)]
        merged = (pl.concat(frames, how="diagonal_relaxed")
                  .sort(["timestamp", "_batch"])
                  .unique(subset=["timestamp"], keep="last", maintain_order=True)
                  .drop("_batch"))
        return validate_ohlcv(merged)
