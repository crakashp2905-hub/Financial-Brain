"""Binary probability calibration fitted on prior, outcome-mature validation windows only."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import fmean
from typing import Literal


Method = Literal["platt", "isotonic", "temperature"]


class WalkForwardCalibrationError(ValueError):
    """Calibration inputs violate chronological, provenance, or sample requirements."""


@dataclass(frozen=True, slots=True)
class ProbabilityRecord:
    forecast_id: str
    probability: float
    outcome: int
    predicted_at: datetime
    outcome_available_at: datetime
    model_sha256: str

    def __post_init__(self) -> None:
        if not self.forecast_id.strip():
            raise WalkForwardCalibrationError("forecast ID is required")
        if not math.isfinite(self.probability) or not 0 <= self.probability <= 1:
            raise WalkForwardCalibrationError("probability must be finite and in [0, 1]")
        if type(self.outcome) is not int or self.outcome not in (0, 1):
            raise WalkForwardCalibrationError("binary outcome must be 0 or 1")
        for value in (self.predicted_at, self.outcome_available_at):
            if value.tzinfo is None or value.utcoffset() is None:
                raise WalkForwardCalibrationError("forecast and outcome clocks must be timezone-aware")
        if self.outcome_available_at <= self.predicted_at:
            raise WalkForwardCalibrationError("outcome cannot be available before its forecast")
        if len(self.model_sha256) != 64 or any(c not in "0123456789abcdef" for c in self.model_sha256):
            raise WalkForwardCalibrationError("model identity must be lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class CalibrationWindow:
    window_id: str
    calibration_records: tuple[ProbabilityRecord, ...]
    evaluation_records: tuple[ProbabilityRecord, ...]


@dataclass(frozen=True, slots=True)
class CalibratedProbability:
    forecast_id: str
    raw_probability: float
    calibrated_probability: float
    outcome: int
    status: str


@dataclass(frozen=True, slots=True)
class CalibrationWindowReport:
    window_id: str
    method: str
    calibration_count: int
    evaluation_count: int
    status: str
    calibrator_sha256: str
    evidence_sha256: str
    brier_before: float
    brier_after: float
    forecasts: tuple[CalibratedProbability, ...]


def _logit(probability: float) -> float:
    clipped = min(1 - 1e-12, max(1e-12, probability))
    return math.log(clipped / (1 - clipped))


def _sigmoid(value: float) -> float:
    if value >= 0:
        exp = math.exp(-value)
        return 1 / (1 + exp)
    exp = math.exp(value)
    return exp / (1 + exp)


def _brier(records: tuple[ProbabilityRecord, ...], values: tuple[float, ...]) -> float:
    return fmean((value - row.outcome) ** 2 for row, value in zip(records, values, strict=True))


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _fit(method: Method, rows: tuple[ProbabilityRecord, ...], minimum: int) -> tuple[object, str, str]:
    outcomes = {row.outcome for row in rows}
    if len(rows) < minimum or len(outcomes) < 2:
        return None, "", "UNCALIBRATED_INSUFFICIENT_VALIDATION_SUPPORT"
    if method == "platt":
        from sklearn.linear_model import LogisticRegression

        model = LogisticRegression(C=1.0, solver="lbfgs", max_iter=1000)
        model.fit([[_logit(row.probability)] for row in rows], [row.outcome for row in rows])
        params = {"intercept": [float(x) for x in model.intercept_],
                  "coefficient": [[float(x) for x in r] for r in model.coef_],
                  "regularization_C": 1.0}

        def apply(probability: float) -> float:
            return float(model.predict_proba([[_logit(probability)]])[0][1])
    elif method == "isotonic":
        from sklearn.isotonic import IsotonicRegression

        model = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip")
        model.fit([row.probability for row in rows], [row.outcome for row in rows])
        params = {"x_thresholds": [float(x) for x in model.X_thresholds_],
                  "y_thresholds": [float(y) for y in model.y_thresholds_],
                  "out_of_bounds": "clip"}

        def apply(probability: float) -> float:
            return float(model.predict([probability])[0])
    else:
        grid = tuple(math.exp(index / 20) for index in range(-32, 33))

        def loss(temperature: float) -> float:
            return fmean(-(
                row.outcome * math.log(max(1e-15, min(1 - 1e-15,
                    _sigmoid(_logit(row.probability) / temperature)))) +
                (1 - row.outcome) * math.log(max(1e-15, min(1 - 1e-15,
                    1 - _sigmoid(_logit(row.probability) / temperature))))
            ) for row in rows)

        temperature = min(grid, key=lambda value: (loss(value), value))
        params = {"temperature": temperature, "selection": "fixed_log_grid_minimum_nll"}

        def apply(probability: float) -> float:
            return _sigmoid(_logit(probability) / temperature)
    return apply, _digest({"method": method, "training_ids": [row.forecast_id for row in rows],
                           "training_outcomes": [row.outcome for row in rows], "parameters": params}), "CALIBRATED"


def calibrate_walk_forward(
    windows: tuple[CalibrationWindow, ...], *, method: Method,
    minimum_validation_observations: int = 30,
    evaluation_as_of: datetime,
) -> tuple[CalibrationWindowReport, ...]:
    """Apply Platt, isotonic, or temperature calibration over ordered prior validation windows.

    Every calibration label must mature before its window's first evaluation prediction. Each
    evaluation label must mature by `evaluation_as_of`. Low-support windows return raw
    probabilities with an explicit uncalibrated status instead of fitting on holdout outcomes.
    """
    if method not in {"platt", "isotonic", "temperature"}:
        raise WalkForwardCalibrationError("unsupported calibration method")
    if not isinstance(evaluation_as_of, datetime) or evaluation_as_of.tzinfo is None:
        raise WalkForwardCalibrationError("evaluation as-of time must be timezone-aware")
    if type(minimum_validation_observations) is not int or minimum_validation_observations < 10:
        raise WalkForwardCalibrationError("minimum validation observations must be at least ten")
    if not isinstance(windows, tuple) or not windows:
        raise WalkForwardCalibrationError("one or more frozen calibration windows are required")
    reports = []
    previous_eval_end: datetime | None = None
    for window in windows:
        if not isinstance(window, CalibrationWindow) or not window.window_id.strip():
            raise WalkForwardCalibrationError("calibration windows must be typed and identified")
        calibration, evaluation = window.calibration_records, window.evaluation_records
        if not calibration or not evaluation:
            raise WalkForwardCalibrationError("each window needs prior validation and evaluation records")
        calibration_ids = [row.forecast_id for row in calibration]
        evaluation_ids = [row.forecast_id for row in evaluation]
        if len(set(calibration_ids + evaluation_ids)) != len(calibration_ids + evaluation_ids):
            raise WalkForwardCalibrationError("forecast IDs must be unique within a calibration window")
        eval_times = [row.predicted_at for row in evaluation]
        if eval_times != sorted(eval_times) or len(set(eval_times)) != len(eval_times):
            raise WalkForwardCalibrationError("evaluation forecasts must be strictly chronological")
        first_eval = eval_times[0]
        if previous_eval_end is not None and first_eval <= previous_eval_end:
            raise WalkForwardCalibrationError("walk-forward evaluation windows must be non-overlapping and ordered")
        previous_eval_end = eval_times[-1]
        models = {row.model_sha256 for row in (*calibration, *evaluation)}
        if len(models) != 1:
            raise WalkForwardCalibrationError("calibration and evaluation forecasts must share one model hash")
        if any(row.predicted_at >= first_eval or row.outcome_available_at >= first_eval for row in calibration):
            raise WalkForwardCalibrationError("calibration forecasts and outcomes must precede evaluation")
        if any(row.outcome_available_at > evaluation_as_of for row in evaluation):
            raise WalkForwardCalibrationError("evaluation includes an outcome not matured by as-of time")
        transform, calibrator_hash, status = _fit(method, calibration, minimum_validation_observations)
        if transform is None:
            calibrated = tuple(row.probability for row in evaluation)
        else:
            calibrated = tuple(transform(row.probability) for row in evaluation)  # type: ignore[operator]
        if any(not math.isfinite(value) or not 0 <= value <= 1 for value in calibrated):
            raise WalkForwardCalibrationError("calibrator emitted probability outside [0, 1]")
        before, after = _brier(evaluation, tuple(row.probability for row in evaluation)), _brier(evaluation, calibrated)
        outputs = tuple(CalibratedProbability(row.forecast_id, row.probability, value, row.outcome, status)
                        for row, value in zip(evaluation, calibrated, strict=True))
        body = {"window_id": window.window_id, "method": method, "model_sha256": next(iter(models)),
                "calibration_ids": calibration_ids, "calibrator_sha256": calibrator_hash,
                "evaluation_ids": evaluation_ids,
                "outputs": [[row.forecast_id, row.calibrated_probability] for row in outputs],
                "status": status, "brier_before": before, "brier_after": after,
                "evaluation_as_of": evaluation_as_of.astimezone(timezone.utc).isoformat()}
        reports.append(CalibrationWindowReport(window.window_id, method, len(calibration), len(evaluation),
                                               status, calibrator_hash, _digest(body), before, after, outputs))
    return tuple(reports)


__all__ = ["CalibratedProbability", "CalibrationWindow", "CalibrationWindowReport",
           "ProbabilityRecord", "WalkForwardCalibrationError", "calibrate_walk_forward"]
