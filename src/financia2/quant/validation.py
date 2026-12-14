from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TemporalSplit:
    train_end: int
    test_start: int
    test_end: int


def chronological_split(n_rows: int, test_fraction: float = 0.2) -> TemporalSplit:
    if n_rows < 10:
        raise ValueError("At least 10 observations are required")
    if not 0.05 <= test_fraction <= 0.5:
        raise ValueError("test_fraction must be between 0.05 and 0.50")
    split_at = int(n_rows * (1 - test_fraction))
    if split_at < 5 or n_rows - split_at < 2:
        raise ValueError("Split leaves too few observations")
    return TemporalSplit(train_end=split_at, test_start=split_at, test_end=n_rows)


def walk_forward_splits(
    n_rows: int, train_bars: int, test_bars: int, step_bars: int | None = None,
    embargo_bars: int = 0,
) -> list[TemporalSplit]:
    if min(n_rows, train_bars, test_bars) <= 0 or embargo_bars < 0:
        raise ValueError("Invalid walk-forward parameters")
    step = step_bars or test_bars
    if step <= 0:
        raise ValueError("step_bars must be positive")
    splits: list[TemporalSplit] = []
    train_end = train_bars
    while train_end + embargo_bars + test_bars <= n_rows:
        test_start = train_end + embargo_bars
        test_end = test_start + test_bars
        splits.append(TemporalSplit(train_end=train_end, test_start=test_start, test_end=test_end))
        train_end += step
    if not splits:
        raise ValueError("Not enough rows for one walk-forward fold")
    return splits
