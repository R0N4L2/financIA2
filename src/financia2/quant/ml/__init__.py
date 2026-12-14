"""Causal machine-learning / statistical strategy families (paper research only).

Every family is a pure function ``f(frame, **params) -> np.ndarray`` returning a target exposure
in [0, 1] decided at the close of bar t with data <= t. Models re-fit themselves on a trailing,
purged and embargoed window (see :mod:`financia2.quant.ml.models`), so the walk-forward can
compute each candidate once over the whole series without look-ahead.
"""
from __future__ import annotations

from financia2.quant.ml.features import FEATURE_NAMES, causal_features, forward_up_label, training_indices
from financia2.quant.ml.models import bayes_trend, hmm_regime, ml_gbm, ml_logistic

__all__ = [
    "FEATURE_NAMES", "bayes_trend", "causal_features", "forward_up_label", "hmm_regime", "ml_gbm",
    "ml_logistic", "training_indices",
]
