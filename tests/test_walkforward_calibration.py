from datetime import datetime, timedelta, timezone
from dataclasses import replace

import pytest

from financial_brain.forecasting.walkforward_calibration import (
    CalibrationWindow, ProbabilityRecord, WalkForwardCalibrationError,
    calibrate_walk_forward,
)


T0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
MODEL = "a" * 64


def record(index, *, offset=0, outcome=None, model=MODEL):
    predicted = T0 + timedelta(days=index + offset)
    label = index % 2 if outcome is None else outcome
    probability = 0.35 if label else 0.65
    return ProbabilityRecord(f"f{offset}-{index}", probability, label, predicted,
                             predicted + timedelta(days=1), model)


@pytest.mark.parametrize("method", ["platt", "isotonic", "temperature"])
def test_walk_forward_calibrator_fits_prior_window_and_emits_bounded_probabilities(method):
    calibration = tuple(record(i) for i in range(40))
    evaluation = tuple(record(i, offset=100) for i in range(10))
    window = CalibrationWindow("q1", calibration, evaluation)
    report = calibrate_walk_forward((window,), method=method, minimum_validation_observations=30,
                                    evaluation_as_of=T0 + timedelta(days=200))[0]
    assert report.status == "CALIBRATED"
    assert report.calibration_count == 40 and report.evaluation_count == 10
    assert report.calibrator_sha256 and report.evidence_sha256
    assert all(0 <= row.calibrated_probability <= 1 for row in report.forecasts)


def test_future_outcomes_do_not_change_prior_fitted_calibrator():
    calibration = tuple(record(i) for i in range(40))
    evaluation = tuple(record(i, offset=100) for i in range(10))
    changed_outcomes = tuple(replace(row, outcome=1 - row.outcome) for row in evaluation)
    first = calibrate_walk_forward((CalibrationWindow("q1", calibration, evaluation),),
                                   method="temperature", minimum_validation_observations=30,
                                   evaluation_as_of=T0 + timedelta(days=200))[0]
    second = calibrate_walk_forward((CalibrationWindow("q1", calibration, changed_outcomes),),
                                    method="temperature", minimum_validation_observations=30,
                                    evaluation_as_of=T0 + timedelta(days=200))[0]
    assert [row.calibrated_probability for row in first.forecasts] == [
        row.calibrated_probability for row in second.forecasts]
    assert first.calibrator_sha256 == second.calibrator_sha256


def test_insufficient_prior_validation_support_is_explicitly_uncalibrated():
    report = calibrate_walk_forward((CalibrationWindow(
        "small", tuple(record(i) for i in range(8)), tuple(record(i, offset=20) for i in range(3))),),
        method="isotonic", minimum_validation_observations=30,
        evaluation_as_of=T0 + timedelta(days=50))[0]
    assert report.status == "UNCALIBRATED_INSUFFICIENT_VALIDATION_SUPPORT"
    assert all(row.raw_probability == row.calibrated_probability for row in report.forecasts)


def test_future_or_mismatched_calibration_data_is_rejected():
    calibration = tuple(record(i) for i in range(40))
    evaluation = tuple(record(i, offset=10) for i in range(10))
    with pytest.raises(WalkForwardCalibrationError, match="must precede evaluation"):
        calibrate_walk_forward((CalibrationWindow("leak", calibration, evaluation),), method="platt",
                               evaluation_as_of=T0 + timedelta(days=100))
    mixed = tuple(record(i, offset=100, model="b" * 64) for i in range(10))
    with pytest.raises(WalkForwardCalibrationError, match="share one model hash"):
        calibrate_walk_forward((CalibrationWindow("mixed", calibration, mixed),), method="platt",
                               evaluation_as_of=T0 + timedelta(days=200))
