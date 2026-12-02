"""Detectors compared in M5. Each turns a feature frame into one alert flag per row.

* ``state_rule``: the port went from up to down (the M4 health rule, per interface).
* ``zscore``: the received byte rate is more than 4 EWMA standard deviations below its
  average (the M3 statistic).
* ``level``: the received byte rate fell below 10% of its EWMA (the M3 level rule).
* ``iforest``: an Isolation Forest trained on the period before any labelled event. Its
  alert threshold is a quantile of the training scores, so it is fixed without labels.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

from infraguard.ml.frames import MODEL_FEATURES

Z_ALERT = -4.0
LEVEL_FRACTION = 0.1


def state_rule(frame: pd.DataFrame) -> pd.Series[bool]:
    return frame["went_down"] == 1


def zscore(frame: pd.DataFrame) -> pd.Series[bool]:
    return frame["in_z"] < Z_ALERT


def level(frame: pd.DataFrame) -> pd.Series[bool]:
    prev = frame["in_ewma_prev"]
    return (prev > 0) & (frame["in_ratio"] < LEVEL_FRACTION)


RULES: dict[str, Callable[[pd.DataFrame], pd.Series[bool]]] = {
    "state_rule": state_rule,
    "zscore": zscore,
    "level": level,
}


@dataclass(frozen=True, slots=True)
class IForestConfig:
    n_estimators: int = 200
    max_samples: int = 256
    # Share of TRAINING rows allowed above the threshold. Chosen before looking at test data.
    train_alert_rate: float = 0.001
    random_state: int = 7


@dataclass(frozen=True, slots=True)
class TrainedIForest:
    model: IsolationForest
    threshold: float  # alert when score_samples() is below this

    def scores(self, frame: pd.DataFrame) -> np.ndarray:
        """Higher = more anomalous (sign flipped from scikit-learn's convention)."""
        scores: np.ndarray = -self.model.score_samples(frame[MODEL_FEATURES].astype(float))
        return scores

    def alerts(self, frame: pd.DataFrame) -> pd.Series[bool]:
        return pd.Series(self.scores(frame) > self.threshold, index=frame.index)


def train_iforest(train: pd.DataFrame, cfg: IForestConfig = IForestConfig()) -> TrainedIForest:
    x = train[MODEL_FEATURES].astype(float)  # keep column names: the model checks them
    model = IsolationForest(
        n_estimators=cfg.n_estimators,
        max_samples=min(cfg.max_samples, len(x)),
        random_state=cfg.random_state,
    ).fit(x)
    train_scores = -model.score_samples(x)
    threshold = float(np.quantile(train_scores, 1.0 - cfg.train_alert_rate))
    return TrainedIForest(model=model, threshold=threshold)
