from datetime import datetime, timedelta, timezone
from dataclasses import replace

import pytest
from hypothesis import given, settings, strategies as st

from financial_brain.forward_edge.risk_allocator import RiskAllocationPolicy
from financial_brain.learning.bandit_portfolio import (
    BanditPortfolioCandidate,
    BanditPortfolioError,
    project_bandit_portfolio,
)


NOW = datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc)


def candidates():
    return tuple(BanditPortfolioCandidate(
        f"MOM-{index}", f"NSE:NAME-{index}", "MOMENTUM",
        10.0 - index, 0.2, 25.0 + index, "a" * 64, NOW - timedelta(minutes=1),
    ) for index in range(1, 4))


def policy():
    return RiskAllocationPolicy(
        max_invested_fraction=0.9, max_single_name_fraction=0.5,
        sector_caps={"MOMENTUM": 0.3}, target_portfolio_volatility=0.5,
        volatility_penalty=0.0, cvar_penalty=0.0, concentration_penalty=0.0,
        step_size=0.01, iterations=100,
    )


def test_three_correlated_momentum_arms_share_one_cluster_limit():
    matrix = ((1.0, 0.95, 0.95), (0.95, 1.0, 0.95), (0.95, 0.95, 1.0))
    kwargs = dict(
        candidates=candidates(), correlation_matrix=matrix, policy=policy(),
        decision_at=NOW, correlation_available_at=NOW - timedelta(minutes=2),
        correlation_evidence_sha256="b" * 64,
    )
    first = project_bandit_portfolio(**kwargs)
    repeat = project_bandit_portfolio(**kwargs)
    assert first.receipt_sha256 == repeat.receipt_sha256
    assert sum(first.arm_weights.values()) <= 0.9 + 1e-10
    assert first.cluster_weights["MOMENTUM"] <= 0.3 + 1e-8
    assert first.cluster_weights["MOMENTUM"] == pytest.approx(0.3)
    assert first.forecast_portfolio_volatility <= 0.5 + 1e-10
    assert all("CORRELATED_CLUSTER_CONCENTRATION_CAP" in reasons
               for reasons in first.limit_reasons.values())
    assert first.physical_execution_authorized is False


def test_risk_inputs_unavailable_at_decision_fail_closed():
    rows = candidates()
    future = (rows[0],) + tuple(
        BanditPortfolioCandidate(
            row.arm_id, row.instrument_id, row.correlation_cluster, row.expected_net_alpha_bps,
            row.volatility, row.cvar_loss_bps, row.risk_evidence_sha256, NOW + timedelta(seconds=1),
        ) for row in rows[1:]
    )
    with pytest.raises(BanditPortfolioError, match="available at decision time"):
        project_bandit_portfolio(
            future, ((1.0, 0.95, 0.95), (0.95, 1.0, 0.95), (0.95, 0.95, 1.0)), policy(),
            decision_at=NOW, correlation_available_at=NOW - timedelta(minutes=2),
            correlation_evidence_sha256="b" * 64,
        )


def test_policy_requires_caps_for_all_and_only_present_clusters():
    with pytest.raises(BanditPortfolioError, match="exactly cover"):
        project_bandit_portfolio(
            candidates(), ((1.0, 0.95, 0.95), (0.95, 1.0, 0.95), (0.95, 0.95, 1.0)),
            RiskAllocationPolicy(0.9, 0.5, {"BANK": 0.3}, 0.5, 0.0, 0.0, 0.0),
            decision_at=NOW, correlation_available_at=NOW - timedelta(minutes=2),
            correlation_evidence_sha256="b" * 64,
        )


@given(coverage=st.floats(min_value=0.0, max_value=0.999999,
                          allow_nan=False, allow_infinity=False))
@settings(max_examples=40, derandomize=True)
def test_any_missing_joint_risk_coverage_halts_allocation_to_cash(coverage):
    rows = candidates()
    incomplete = (replace(rows[0], data_coverage_fraction=coverage), *rows[1:])
    result = project_bandit_portfolio(
        incomplete, ((1.0, 0.95, 0.95), (0.95, 1.0, 0.95), (0.95, 0.95, 1.0)),
        policy(), decision_at=NOW,
        correlation_available_at=NOW - timedelta(minutes=2),
        correlation_evidence_sha256="b" * 64,
    )
    assert result.cash_weight == 1.0
    assert set(result.arm_weights.values()) == {0.0}
    assert all(reasons == ("PORTFOLIO_HALTED_FOR_INCOMPLETE_RISK_DATA",)
               for reasons in result.limit_reasons.values())
    assert result.physical_execution_authorized is False
