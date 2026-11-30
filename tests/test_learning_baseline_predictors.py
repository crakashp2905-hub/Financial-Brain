from datetime import datetime, timedelta, timezone
import math

import pytest

from financial_brain.learning.baseline_predictors import (
    BaselinePredictorError, ForecastSample, tune_tree_forecast_baseline,
    walk_forward_baseline_predictions,
)


T0 = datetime(2025, 1, 1, tzinfo=timezone.utc)


def samples(count=100):
    output = []
    for index in range(count):
        direction = 0.01 if index % 3 else -0.01
        output.append(ForecastSample(
            f"s{index}", T0 + timedelta(days=index), T0 + timedelta(days=index + 1),
            (float(index % 11), float(index % 7)), direction + 0.0001 * index,
        ))
    return tuple(output)


def test_walk_forward_fits_three_predictors_and_purges_unmatured_labels():
    result = walk_forward_baseline_predictions(samples(), minimum_training_rows=20,
                                                test_block_rows=10, step_rows=10, embargo_bars=1)
    assert result
    assert all(row.train_count >= 20 for row in result)
    assert all(math.isfinite(row.linear_prediction) and math.isfinite(row.ridge_prediction)
               for row in result)
    assert all(0 <= row.logistic_up_probability <= 1 for row in result)
    assert len({row.train_manifest_sha256 for row in result}) > 1


@pytest.mark.parametrize("bad", [
    lambda rows: tuple(reversed(rows)),
    lambda rows: (rows[0], rows[0], *rows[2:]),
    lambda rows: tuple(ForecastSample(row.sample_id, row.decision_at, row.decision_at - timedelta(days=1),
                                     row.features, row.forward_return) for row in rows),
])
def test_invalid_chronology_or_label_availability_is_rejected(bad):
    with pytest.raises(BaselinePredictorError):
        walk_forward_baseline_predictions(bad(samples()), minimum_training_rows=20)


def test_no_test_fold_after_minimum_training_fails_closed():
    with pytest.raises(BaselinePredictorError, match="does not contain a test fold"):
        walk_forward_baseline_predictions(samples(15), minimum_training_rows=20)


def test_tree_search_has_bounded_grid_and_does_not_select_using_test_labels():
    rows = samples(100)
    report = tune_tree_forecast_baseline(rows, validation_start_index=50, test_start_index=75,
                                         max_configurations=3, minimum_training_rows=20)
    changed_test = tuple(
        ForecastSample(row.sample_id, row.decision_at, row.label_available_at, row.features,
                       row.forward_return + 5.0 if index >= 75 else row.forward_return)
        for index, row in enumerate(rows)
    )
    changed_report = tune_tree_forecast_baseline(
        changed_test, validation_start_index=50, test_start_index=75,
        max_configurations=3, minimum_training_rows=20,
    )
    assert report.selected_parameters == changed_report.selected_parameters
    assert report.validation_rmse == changed_report.validation_rmse
    assert report.test_predictions == changed_report.test_predictions
    assert report.test_actual_returns != changed_report.test_actual_returns
    assert len(report.tuning_manifest_sha256) == len(report.training_manifest_sha256) == 64


def test_tree_search_purges_validation_labels_not_matured_before_test():
    rows = list(samples(60))
    rows[49] = ForecastSample("late-label", rows[49].decision_at,
                              rows[50].decision_at + timedelta(days=1),
                              rows[49].features, rows[49].forward_return)
    report = tune_tree_forecast_baseline(tuple(rows), validation_start_index=30, test_start_index=50,
                                         minimum_training_rows=20)
    assert "late-label" not in report.training_sample_ids
