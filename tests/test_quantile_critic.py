from __future__ import annotations

import pytest

from financial_brain.learning.quantile_critic import (
    QuantileCriticError,
    QuantileTrainingRow,
    fit_linear_quantile_critic,
)


def _rows():
    return tuple(QuantileTrainingRow((float(x),), 0.02 * x + noise)
                 for x, noise in ((-1, -0.003), (-1, 0.0), (-1, 0.003),
                                  (1, -0.003), (1, 0.0), (1, 0.003)))


def test_linear_quantile_critic_is_deterministic_and_returns_ordered_bounded_values():
    kwargs = dict(rows=_rows(), quantile_levels=(0.1, 0.5, 0.9), learning_rate=0.01,
                  steps=300, huber_kappa=0.01, bounds=(-0.025, 0.025))
    first = fit_linear_quantile_critic(**kwargs)
    second = fit_linear_quantile_critic(**kwargs)
    assert first == second
    predicted = first.predict((0.5,))
    assert tuple(sorted(predicted)) == predicted
    assert all(-0.025 <= value <= 0.025 for value in predicted)
    assert first.final_loss >= 0 and first.research_only and not first.promotion_authorized


def test_predictions_clip_to_frozen_financial_bounds():
    critic = fit_linear_quantile_critic(
        (QuantileTrainingRow((1.0,), 0.015), QuantileTrainingRow((2.0,), 0.019)),
        quantile_levels=(0.5,), learning_rate=0.001, steps=200,
        bounds=(-0.02, 0.02), huber_kappa=0.01,
    )
    assert critic.predict((1_000.0,)) == (0.02,)


@pytest.mark.parametrize("kwargs", [
    {"rows": (QuantileTrainingRow((1.0,), 0.0),)},
    {"quantile_levels": (0.5, 0.5)},
    {"steps": 0},
    {"bounds": (1.0, -1.0)},
])
def test_invalid_critic_inputs_fail_closed(kwargs):
    values = dict(rows=_rows(), quantile_levels=(0.5,), steps=10, bounds=(-0.1, 0.1))
    values.update(kwargs)
    with pytest.raises(QuantileCriticError):
        fit_linear_quantile_critic(**values)


def test_feature_width_nonfinite_and_target_bound_mismatches_are_rejected():
    model = fit_linear_quantile_critic(_rows(), quantile_levels=(0.5,), steps=5)
    with pytest.raises(QuantileCriticError, match="width"):
        model.predict((1.0, 2.0))
    with pytest.raises(QuantileCriticError, match="finite"):
        model.predict((float("nan"),))
    with pytest.raises(QuantileCriticError, match="bounds"):
        fit_linear_quantile_critic((QuantileTrainingRow((1.0,), 2.0),
                                    QuantileTrainingRow((2.0,), 3.0)), bounds=(-1.0, 1.0))
