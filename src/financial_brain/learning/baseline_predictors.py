"""Chronological, train-normalized linear/ridge/logistic forecasting baselines."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any


class BaselinePredictorError(ValueError):
    """Invalid sample chronology, feature data, or walk-forward fold contract."""


@dataclass(frozen=True, slots=True)
class ForecastSample:
    sample_id: str
    decision_at: datetime
    label_available_at: datetime
    features: tuple[float, ...]
    forward_return: float

    def __post_init__(self) -> None:
        if not self.sample_id.strip():
            raise BaselinePredictorError("sample ID is required")
        for value, name in ((self.decision_at, "decision"), (self.label_available_at, "label availability")):
            if value.tzinfo is None or value.utcoffset() is None:
                raise BaselinePredictorError(f"{name} timestamp must be timezone-aware")
        if self.label_available_at < self.decision_at:
            raise BaselinePredictorError("label cannot be available before its feature decision time")
        if not self.features or any(not math.isfinite(value) for value in self.features):
            raise BaselinePredictorError("feature vectors must be non-empty and finite")
        if not math.isfinite(self.forward_return) or self.forward_return <= -1:
            raise BaselinePredictorError("forward return must be finite and above -100 percent")


@dataclass(frozen=True, slots=True)
class ForecastPrediction:
    sample_id: str
    decision_at: datetime
    actual_return: float
    linear_prediction: float
    ridge_prediction: float
    logistic_up_probability: float
    train_count: int
    train_manifest_sha256: str
    model_parameter_sha256: str


def _digest(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def walk_forward_baseline_predictions(
    samples: tuple[ForecastSample, ...], *, minimum_training_rows: int = 40,
    test_block_rows: int = 20, step_rows: int = 20, embargo_bars: int = 0,
    logistic_direction_threshold: float = 0.0,
) -> tuple[ForecastPrediction, ...]:
    """Fit chronological folds; each StandardScaler sees training rows only.

    Rows whose labels have not matured by the first test decision are purged from training.
    The linear/ridge models predict forward return; logistic predicts the thresholded return
    direction. This measures forecast outputs and does not itself imply tradability.
    """
    if not isinstance(samples, tuple) or len(samples) < 2:
        raise BaselinePredictorError("chronological samples must be a tuple with multiple rows")
    if any(not isinstance(row, ForecastSample) for row in samples):
        raise BaselinePredictorError("samples must use ForecastSample records")
    decisions = [row.decision_at for row in samples]
    if decisions != sorted(decisions) or len(set(decisions)) != len(decisions):
        raise BaselinePredictorError("samples must have unique, strictly chronological decisions")
    feature_count = len(samples[0].features)
    if any(len(row.features) != feature_count for row in samples):
        raise BaselinePredictorError("all feature vectors must have the same width")
    if (type(minimum_training_rows) is not int or minimum_training_rows < 10
            or type(test_block_rows) is not int or test_block_rows < 1
            or type(step_rows) is not int or step_rows < 1
            or type(embargo_bars) is not int or embargo_bars < 0
            or isinstance(logistic_direction_threshold, bool)
            or not math.isfinite(logistic_direction_threshold)):
        raise BaselinePredictorError("walk-forward fold sizes, embargo, or direction threshold are invalid")

    from sklearn.linear_model import LinearRegression, LogisticRegression, Ridge
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    predictions: list[ForecastPrediction] = []
    first_test = minimum_training_rows + embargo_bars
    while first_test < len(samples):
        test_start = first_test
        test_end = min(test_start + test_block_rows, len(samples))
        test_rows = samples[test_start:test_end]
        cutoff = test_rows[0].decision_at
        train_rows = [row for row in samples[:test_start - embargo_bars]
                      if row.label_available_at < cutoff]
        if len(train_rows) < minimum_training_rows:
            first_test += step_rows
            continue
        x_train = [list(row.features) for row in train_rows]
        y_train = [row.forward_return for row in train_rows]
        labels = [int(row.forward_return > logistic_direction_threshold) for row in train_rows]
        if len(set(labels)) != 2:
            raise BaselinePredictorError("each training fold needs both logistic direction classes")
        linear = make_pipeline(StandardScaler(), LinearRegression()).fit(x_train, y_train)
        ridge = make_pipeline(StandardScaler(), Ridge(alpha=1.0)).fit(x_train, y_train)
        logistic = make_pipeline(StandardScaler(), LogisticRegression(C=1.0, max_iter=1000,
                                                                       class_weight="balanced"))
        logistic.fit(x_train, labels)
        train_manifest = [{"sample_id": row.sample_id, "decision_at": row.decision_at.isoformat(),
                           "label_available_at": row.label_available_at.isoformat(),
                           "features": row.features, "target": row.forward_return} for row in train_rows]
        train_hash = _digest(train_manifest)
        parameter_hash = _digest({"linear": "StandardScaler+LinearRegression",
                                  "ridge": {"pipeline": "StandardScaler+Ridge", "alpha": 1.0},
                                  "logistic": {"pipeline": "StandardScaler+LogisticRegression",
                                               "C": 1.0, "class_weight": "balanced",
                                               "threshold": logistic_direction_threshold},
                                  "seed": "deterministic sklearn solver configuration"})
        for row in test_rows:
            x = [list(row.features)]
            probabilities = logistic.predict_proba(x)[0]
            up_index = list(logistic.classes_).index(1)
            predictions.append(ForecastPrediction(
                row.sample_id, row.decision_at, row.forward_return,
                float(linear.predict(x)[0]), float(ridge.predict(x)[0]),
                float(probabilities[up_index]), len(train_rows), train_hash, parameter_hash,
            ))
        first_test += step_rows
    if not predictions:
        raise BaselinePredictorError("sample set does not contain a test fold after training and embargo")
    return tuple(predictions)


__all__ = ["BaselinePredictorError", "ForecastPrediction", "ForecastSample",
           "walk_forward_baseline_predictions"]
