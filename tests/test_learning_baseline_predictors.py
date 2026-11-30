from datetime import datetime, timedelta, timezone
import math

import pytest

from financial_brain.learning.baseline_predictors import (
    BaselinePredictorError, ForecastSample, walk_forward_baseline_predictions,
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
