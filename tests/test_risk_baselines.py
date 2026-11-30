from __future__ import annotations

import pytest

from financial_brain.learning.risk_baselines import (
    BASELINE_IDS,
    RiskBaselineConfig,
    RiskBaselineError,
    RiskBaselineSnapshot,
    evaluate_risk_baseline_suite,
)


def _snapshot(**overrides):
    values = dict(
        as_of_id="2026-11-30T09:15:00Z", dataset_sha256="a" * 64,
        cost_model_sha256="b" * 64, asset_ids=("A", "B", "C"),
        momentum=(0.12, 0.08, -0.02), expected_returns=(0.10, 0.07, 0.01),
        return_uncertainty=(0.01, 0.02, 0.02), volatility=(0.20, 0.10, 0.15),
        transaction_costs=(0.01, 0.01, 0.02),
        covariance=((0.04, 0.005, 0.004), (0.005, 0.01, 0.003), (0.004, 0.003, 0.0225)),
    )
    values.update(overrides)
    return RiskBaselineSnapshot(**values)


def test_three_proper_baselines_share_exact_snapshot_costs_and_weight_caps():
    decisions = evaluate_risk_baseline_suite(_snapshot())
    assert tuple(row.baseline_id for row in decisions) == BASELINE_IDS
    assert len({row.snapshot_sha256 for row in decisions}) == 1
    for row in decisions:
        weights = [weight for _, weight in row.weights]
        assert all(0 <= value <= 0.25 for value in weights)
        assert sum(weights) <= 0.8 + 1e-12
        assert row.cash_weight == pytest.approx(1.0 - sum(weights))
        assert row.research_only and not row.promotion_authorized


def test_momentum_baseline_falls_back_to_cash_when_net_momentum_is_nonpositive():
    snapshot = _snapshot(momentum=(0.01, 0.01, -0.01), transaction_costs=(0.02, 0.02, 0.02))
    decisions = evaluate_risk_baseline_suite(snapshot)
    momentum = decisions[0]
    assert tuple(weight for _, weight in momentum.weights) == (0.0, 0.0, 0.0)
    assert momentum.cash_weight == 1.0


def test_volatility_target_and_robust_uncertainty_change_allocation_deterministically():
    base = evaluate_risk_baseline_suite(_snapshot())
    uncertain = evaluate_risk_baseline_suite(_snapshot(return_uncertainty=(0.08, 0.08, 0.08)))
    assert base == evaluate_risk_baseline_suite(_snapshot())
    assert base[1].forecast_volatility <= RiskBaselineConfig().target_volatility + 1e-12
    assert sum(value for _, value in uncertain[2].weights) <= sum(value for _, value in base[2].weights)


def test_invalid_hashes_dimensions_and_non_psd_covariance_are_rejected():
    with pytest.raises(RiskBaselineError, match="SHA-256"):
        evaluate_risk_baseline_suite(_snapshot(dataset_sha256="bad"))
    with pytest.raises(RiskBaselineError, match="symmetric"):
        evaluate_risk_baseline_suite(_snapshot(covariance=((0.04, 0.0, 0.0),
                                                           (0.01, 0.01, 0.0),
                                                           (0.0, 0.0, 0.0225))))
    with pytest.raises(RiskBaselineError, match="positive semidefinite"):
        evaluate_risk_baseline_suite(_snapshot(covariance=((1.0, 2.0, 0.0),
                                                           (2.0, 1.0, 0.0),
                                                           (0.0, 0.0, 1.0))))


def test_invalid_risk_baseline_configuration_is_rejected():
    with pytest.raises(RiskBaselineError, match="bounds"):
        evaluate_risk_baseline_suite(_snapshot(), config=RiskBaselineConfig(maximum_name_fraction=0))
