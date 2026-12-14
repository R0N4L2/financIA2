from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import polars as pl

from financia2.quant.validation import chronological_split


@dataclass
class TrainingResult:
    model: object
    feature_columns: list[str]
    metrics: dict[str, float]
    train_rows: int
    test_rows: int


def train_next_bar_return_model(
    frame: pl.DataFrame,
    feature_columns: list[str],
    *,
    test_fraction: float = 0.2,
    random_state: int = 42,
) -> TrainingResult:
    """Train a baseline GradientBoosting model with a chronological, leakage-safe split.

    The caller must provide causal features and a `target_return` column whose value at
    t is the return from close[t] to close[t+1]. Scalers are intentionally omitted:
    tree models do not require feature scaling. Imputation is not performed silently.
    """
    try:
        from sklearn.ensemble import GradientBoostingRegressor
        from sklearn.metrics import mean_absolute_error, mean_squared_error
    except ImportError as exc:
        raise RuntimeError("Install research extra: pip install -e '.[research]'") from exc

    required = set(feature_columns + ["target_return"])
    missing = sorted(required - set(frame.columns))
    if missing:
        raise ValueError(f"Missing model columns: {missing}")
    data = frame.select(feature_columns + ["target_return"]).drop_nulls()
    if data.height < 50:
        raise ValueError("At least 50 complete observations are required")
    split = chronological_split(data.height, test_fraction)
    x = data.select(feature_columns).to_numpy()
    y = data.get_column("target_return").to_numpy()
    if not np.isfinite(x).all() or not np.isfinite(y).all():
        raise ValueError("Features/target contain non-finite values")

    model = GradientBoostingRegressor(
        n_estimators=150, learning_rate=0.03, max_depth=2,
        loss="huber", random_state=random_state,
    )
    model.fit(x[:split.train_end], y[:split.train_end])
    predicted = model.predict(x[split.test_start:split.test_end])
    actual = y[split.test_start:split.test_end]
    baseline = np.full_like(actual, float(np.mean(y[:split.train_end])))
    metrics = {
        "mae_return": float(mean_absolute_error(actual, predicted)),
        "rmse_return": float(np.sqrt(mean_squared_error(actual, predicted))),
        "directional_accuracy": float(np.mean(np.sign(actual) == np.sign(predicted))),
        "baseline_mae_return": float(mean_absolute_error(actual, baseline)),
    }
    return TrainingResult(model, feature_columns, metrics, split.train_end, split.test_end - split.test_start)
