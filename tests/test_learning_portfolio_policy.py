from decimal import Decimal

import pytest

from financial_brain.learning.portfolio_policy import (
    FrozenPortfolioPolicy,
    PortfolioPolicyError,
    PortfolioRiskSnapshot,
    evaluate_portfolio_policy,
)


def policy(**changes):
    values = {
        "policy_id": "paper-risk-v1", "max_drawdown_fraction": Decimal("0.10"),
        "max_cvar_loss_fraction": Decimal("0.08"), "max_gross_exposure_fraction": Decimal("2"),
        "max_net_exposure_fraction": Decimal("1"), "max_turnover_fraction": Decimal("3"),
        "max_concentration_fraction": Decimal("0.25"), "max_margin_utilization_fraction": Decimal("0.8"),
        "min_liquidity_coverage_fraction": Decimal("1.5"), "version": "1.0.0",
        "policy_sha256": "b" * 64,
    }
    values.update(changes)
    return FrozenPortfolioPolicy(**values)


def snapshot(**changes):
    values = {
        "snapshot_id": "projected-portfolio-1", "drawdown_fraction": Decimal("0.05"),
        "cvar_loss_fraction": Decimal("0.04"), "gross_exposure_fraction": Decimal("1.8"),
        "net_exposure_fraction": Decimal("0.7"), "turnover_fraction": Decimal("2.0"),
        "concentration_fraction": Decimal("0.2"), "margin_utilization_fraction": Decimal("0.6"),
        "liquidity_coverage_fraction": Decimal("2.0"), "as_of_utc": "2026-11-30T09:15:00+05:30",
        "evidence_sha256": "a" * 64,
    }
    values.update(changes)
    return PortfolioRiskSnapshot(**values)


def test_all_portfolio_constraints_pass_for_projected_state():
    result = evaluate_portfolio_policy(policy=policy(), snapshot=snapshot())
    assert result.passed is True
    assert result.reward_eligible is True
    assert result.missing_metrics == ()
    assert result.violations == ()
    assert len(result.decision_sha256) == 64


def test_any_hard_limit_violation_blocks_reward_eligibility():
    result = evaluate_portfolio_policy(
        policy=policy(),
        snapshot=snapshot(drawdown_fraction=Decimal("0.11"), liquidity_coverage_fraction=Decimal("1.2")),
    )
    assert result.passed is False
    assert result.reward_eligible is False
    assert result.violations == ("drawdown_fraction", "liquidity_coverage_fraction")


def test_missing_risk_measurements_fail_closed_instead_of_becoming_zero():
    result = evaluate_portfolio_policy(
        policy=policy(), snapshot=snapshot(cvar_loss_fraction=None, margin_utilization_fraction=None),
    )
    assert result.passed is False
    assert result.reward_eligible is False
    assert result.missing_metrics == ("cvar_loss_fraction", "margin_utilization_fraction")


@pytest.mark.parametrize("changes, message", [
    ({"drawdown_fraction": Decimal("-0.01")}, "non-negative"),
    ({"gross_exposure_fraction": Decimal("NaN")}, "finite"),
    ({"as_of_utc": "2026-11-30 09:15"}, "timezone-aware"),
    ({"evidence_sha256": "bad"}, "SHA-256"),
])
def test_snapshot_values_need_valid_timestamp_and_evidence(changes, message):
    with pytest.raises(PortfolioPolicyError, match=message):
        snapshot(**changes)


def test_policy_limits_must_be_nonnegative_and_hashed():
    with pytest.raises(PortfolioPolicyError, match="non-negative"):
        policy(max_gross_exposure_fraction=Decimal("-1"))
    with pytest.raises(PortfolioPolicyError, match="SHA-256"):
        policy(policy_sha256="bad")
