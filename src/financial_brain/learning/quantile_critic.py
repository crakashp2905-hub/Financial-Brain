"""Deterministic in-house linear quantile critic for offline risk research."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Sequence


class QuantileCriticError(ValueError):
    """Invalid quantile-critic data, optimization settings, or prediction input."""


@dataclass(frozen=True, slots=True)
class QuantileTrainingRow:
    features: tuple[float, ...]
    target_return: float


@dataclass(frozen=True, slots=True)
class LinearQuantileCritic:
    quantile_levels: tuple[float, ...]
    coefficients: tuple[tuple[float, ...], ...]
    bounds: tuple[float, float]
    feature_count: int
    dataset_sha256: str
    final_loss: float
    model_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False

    def predict(self, features: Sequence[float]) -> tuple[float, ...]:
        if len(features) != self.feature_count or any(
                isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                for value in features):
            raise QuantileCriticError("prediction features must be finite and match trained width")
        low, high = self.bounds
        predictions = []
        for coefficients in self.coefficients:
            value = coefficients[0] + math.fsum(weight * feature
                                                 for weight, feature in zip(coefficients[1:], features, strict=True))
            if not math.isfinite(value):
                raise QuantileCriticError("critic prediction became non-finite")
            predictions.append(min(high, max(low, value)))
        # Independent quantile regressions can cross; return a valid ordered
        # distribution while retaining raw fit values for the training loss.
        return tuple(sorted(predictions))


def _huber_loss_and_gradient(prediction: float, target: float, *, tau: float,
                             kappa: float) -> tuple[float, float]:
    error = target - prediction
    absolute = abs(error)
    if absolute <= kappa:
        huber, derivative_error = 0.5 * error * error, error
    else:
        huber, derivative_error = kappa * (absolute - 0.5 * kappa), kappa * math.copysign(1.0, error)
    weight = abs(tau - (1.0 if error < 0 else 0.0))
    return weight * huber / kappa, -weight * derivative_error / kappa


def fit_linear_quantile_critic(rows: tuple[QuantileTrainingRow, ...], *,
                               quantile_levels: tuple[float, ...] = (0.05, 0.5, 0.95),
                               learning_rate: float = 0.01, steps: int = 500,
                               huber_kappa: float = 0.01,
                               bounds: tuple[float, float] = (-1.0, 1.0),
                               l2: float = 0.0) -> LinearQuantileCritic:
    """Fit linear quantiles with deterministic full-batch quantile-Huber updates."""
    if not isinstance(rows, tuple) or len(rows) < 2 or any(not isinstance(row, QuantileTrainingRow) for row in rows):
        raise QuantileCriticError("at least two typed training rows are required")
    feature_count = len(rows[0].features)
    if feature_count < 1 or any(len(row.features) != feature_count for row in rows):
        raise QuantileCriticError("training feature vectors must have fixed positive width")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
           for row in rows for v in (*row.features, row.target_return)):
        raise QuantileCriticError("features and targets must be finite numbers")
    if not isinstance(quantile_levels, tuple) or not quantile_levels or any(
            isinstance(q, bool) or not isinstance(q, (int, float)) or not math.isfinite(q) or not 0 < q < 1
            for q in quantile_levels) or tuple(sorted(set(quantile_levels))) != quantile_levels:
        raise QuantileCriticError("quantile levels must be unique, sorted values in (0, 1)")
    if type(steps) is not int or steps < 1:
        raise QuantileCriticError("steps must be a positive integer")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
           for v in (learning_rate, huber_kappa, l2)) or learning_rate <= 0 or huber_kappa <= 0 or l2 < 0:
        raise QuantileCriticError("learning rate and Huber kappa must be positive; L2 must be nonnegative")
    if (not isinstance(bounds, tuple) or len(bounds) != 2 or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in bounds)
            or bounds[0] >= bounds[1]):
        raise QuantileCriticError("prediction bounds must be a finite ordered pair")
    low, high = bounds
    if any(not low <= row.target_return <= high for row in rows):
        raise QuantileCriticError("training target is outside the frozen return bounds")

    coefficients = [[0.0] * (feature_count + 1) for _ in quantile_levels]
    for _ in range(steps):
        next_coefficients = []
        for level, current in zip(quantile_levels, coefficients, strict=True):
            gradient = [0.0] * len(current)
            for row in rows:
                prediction = current[0] + math.fsum(w * x for w, x in zip(current[1:], row.features, strict=True))
                _, derivative = _huber_loss_and_gradient(prediction, row.target_return,
                                                         tau=level, kappa=huber_kappa)
                gradient[0] += derivative
                for index, feature in enumerate(row.features, start=1):
                    gradient[index] += derivative * feature
            updated = [current[0] - learning_rate * gradient[0] / len(rows)]
            updated.extend(current[index] - learning_rate * (
                gradient[index] / len(rows) + l2 * current[index]
            ) for index in range(1, len(current)))
            if any(not math.isfinite(value) for value in updated):
                raise QuantileCriticError("optimizer produced a non-finite coefficient")
            next_coefficients.append(updated)
        coefficients = next_coefficients

    dataset_hash = hashlib.sha256(json.dumps([
        [list(row.features), row.target_return] for row in rows
    ], sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    loss = math.fsum(_huber_loss_and_gradient(
        coefficients[index][0] + math.fsum(w * x for w, x in zip(coefficients[index][1:], row.features, strict=True)),
        row.target_return,
        tau=level, kappa=huber_kappa,
    )[0] for row in rows for index, level in enumerate(quantile_levels)) / (len(rows) * len(quantile_levels))
    body = {"schema": "fb.learning.linear_quantile_critic.v1", "quantile_levels": quantile_levels,
            "coefficients": coefficients, "bounds": bounds, "feature_count": feature_count,
            "dataset_sha256": dataset_hash, "final_loss": loss, "steps": steps,
            "learning_rate": learning_rate, "huber_kappa": huber_kappa, "l2": l2,
            "research_only": True, "promotion_authorized": False}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return LinearQuantileCritic(quantile_levels, tuple(tuple(c) for c in coefficients),
                                (float(low), float(high)), feature_count, dataset_hash,
                                loss, digest)


__all__ = ["LinearQuantileCritic", "QuantileCriticError", "QuantileTrainingRow",
           "fit_linear_quantile_critic"]
