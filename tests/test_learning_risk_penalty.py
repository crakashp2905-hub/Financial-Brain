from decimal import Decimal

import pytest

from financial_brain.learning.portfolio_policy import (
    FrozenPortfolioPolicy, PortfolioRiskSnapshot, evaluate_portfolio_policy,
)
from financial_brain.learning.risk_penalty import (
    FrozenRiskPenaltyPolicy, RiskPenaltyError, compute_risk_penalty,
)


def snapshot(**changes):
    values = {
        "snapshot_id": "risk-snapshot", "drawdown_fraction": Decimal("0.05"),
        "cvar_loss_fraction": Decimal("0.04"), "gross_exposure_fraction": Decimal("1.8"),
        "net_exposure_fraction": Decimal("0.7"), "turnover_fraction": Decimal("2"),
        "concentration_fraction": Decimal("0.2"), "margin_utilization_fraction": Decimal("0.6"),
        "liquidity_coverage_fraction": Decimal("2"), "as_of_utc": "2026-11-30T09:15:00+05:30",
        "evidence_sha256": "a" * 64,
    }
    values.update(changes)
    return PortfolioRiskSnapshot(**values)


def hard_gate(state):
    policy = FrozenPortfolioPolicy(
        "hard-v1", Decimal("0.1"), Decimal("0.08"), Decimal("2"), Decimal("1"),
        Decimal("3"), Decimal("0.25"), Decimal("0.8"), Decimal("1.5"), "1.0", "b" * 64,
    )
    return evaluate_portfolio_policy(policy=policy, snapshot=state)


def risk_policy(**changes):
    values = {
        "policy_id": "diagnostic-penalty", "version": "1.0.0",
        "coefficients": (("drawdown_fraction", Decimal("2")),
                         ("cvar_loss_fraction", Decimal("3"))),
        "preregistered_at_utc": "2026-11-29T12:00:00Z", "policy_sha256": "c" * 64,
    }
    values.update(changes)
    return FrozenRiskPenaltyPolicy(**values)


def test_frozen_penalty_uses_only_declared_coefficients_after_hard_gate():
    state = snapshot()
    result = compute_risk_penalty(policy=risk_policy(), snapshot=state, hard_gate=hard_gate(state))
    assert result.total_penalty == Decimal("0.22")
    assert result.component_penalties == (
        ("cvar_loss_fraction", Decimal("0.12")),
        ("drawdown_fraction", Decimal("0.10")),
    )
    assert result.diagnostic_only is True
    assert result.hard_gate_passed is True
    assert len(result.evidence_sha256) == 64


def test_failed_hard_gate_cannot_be_offset_by_small_soft_penalty():
    state = snapshot(drawdown_fraction=Decimal("0.11"))
    with pytest.raises(RiskPenaltyError, match="cannot be offset"):
        compute_risk_penalty(policy=risk_policy(), snapshot=state, hard_gate=hard_gate(state))


def test_policy_snapshot_and_gate_must_match():
    state = snapshot()
    other = snapshot(snapshot_id="different-snapshot")
    with pytest.raises(RiskPenaltyError, match="same portfolio snapshot"):
        compute_risk_penalty(policy=risk_policy(), snapshot=state, hard_gate=hard_gate(other))


def test_missing_penalty_metric_and_unfrozen_policy_fail_closed():
    state = snapshot(cvar_loss_fraction=None)
    with pytest.raises(RiskPenaltyError, match="missing metric"):
        compute_risk_penalty(policy=risk_policy(), snapshot=state, hard_gate=hard_gate(state))
    with pytest.raises(RiskPenaltyError, match="non-negative"):
        risk_policy(coefficients=(("drawdown_fraction", Decimal("-1")),))
    with pytest.raises(RiskPenaltyError, match="timezone-aware"):
        risk_policy(preregistered_at_utc="2026-11-30 10:00")
