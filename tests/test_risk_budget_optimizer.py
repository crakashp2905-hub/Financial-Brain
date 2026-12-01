from __future__ import annotations

import numpy as np
import pytest

from financial_brain.portfolio.risk_budget_optimizer import (
    RiskBudgetOptimizationError,
    optimize_risk_budget,
)


def test_uncertainty_adjusted_expected_excess_is_sized_under_hard_risk_budget():
    result = optimize_risk_budget(
        [0.10], [[0.04]], [0.02], risk_budget=0.10, gross_budget=1.0,
        max_weight=1.0, confidence_z=2.0, risk_aversion=0.0,
    )
    assert result["weights"][0] == pytest.approx(0.5, abs=1e-6)
    assert result["risk"] == pytest.approx(0.10, abs=1e-7)
    assert result["risk"] <= result["risk_budget"] + 1e-8
    assert result["expected_net_excess"] == pytest.approx(0.05)
    assert result["uncertainty_adjusted_net_excess"] == pytest.approx(0.03)
    assert result["feasible"] is True


def test_negative_lower_confidence_edge_allocates_to_cash():
    result = optimize_risk_budget(
        [0.01], [[0.02]], [0.02], risk_budget=0.20, max_weight=1.0,
        confidence_z=1.645,
    )
    assert np.allclose(result["weights"], [0.0], atol=1e-9)
    assert result["uncertainty_adjusted_net_excess"] == pytest.approx(0.0)


def test_turnover_cost_and_prior_holdings_are_accounted_for():
    result = optimize_risk_budget(
        [0.04], [[0.01]], [0.0], risk_budget=0.5, gross_budget=1.0,
        max_weight=1.0, previous_weights=[0.25], turnover_cost=[0.2],
        confidence_z=0.0, risk_aversion=0.0,
    )
    assert result["weights"][0] == pytest.approx(0.25, abs=1e-6)
    assert result["turnover"] == pytest.approx(0.0, abs=1e-6)
    assert result["turnover_cost"] == pytest.approx(0.0, abs=1e-8)


@pytest.mark.parametrize("covariance", [
    [[1.0, 0.5], [0.4, 1.0]],
    [[1.0, 0.0], [0.0, -0.1]],
])
def test_non_symmetric_or_indefinite_covariance_fails_closed(covariance):
    with pytest.raises(RiskBudgetOptimizationError, match="covariance"):
        optimize_risk_budget([0.1, 0.1], covariance, [0.01, 0.01], risk_budget=0.2)


def test_invalid_dimensions_and_negative_uncertainty_fail_closed():
    with pytest.raises(RiskBudgetOptimizationError, match="dimensions"):
        optimize_risk_budget([0.1, 0.2], [[0.1]], [0.01], risk_budget=0.2)
    with pytest.raises(RiskBudgetOptimizationError, match="uncertainty"):
        optimize_risk_budget([0.1], [[0.1]], [-0.01], risk_budget=0.2)
