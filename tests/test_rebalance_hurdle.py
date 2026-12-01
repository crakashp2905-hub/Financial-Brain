from datetime import datetime, timezone
from decimal import Decimal

import pytest

from financial_brain.features.rebalance_hurdle import (
    RebalanceAction,
    RebalanceHurdleError,
    RebalanceHurdleInput,
    evaluate_rebalance_hurdle,
)


def _input(**overrides):
    fields = {
        "decision_id": "rebalance-001",
        "as_of": datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc),
        "source_available_at": datetime(2026, 12, 1, 8, 59, tzinfo=timezone.utc),
        "source_id": "ETF_MF_REBALANCE_MODEL",
        "source_snapshot_sha256": "a" * 64,
        "expected_improvement_inr": Decimal("125"),
        "transaction_cost_inr": Decimal("35"),
        "settlement_opportunity_cost_inr": Decimal("20"),
        "exit_load_and_tax_inr": Decimal("10"),
        "uncertainty_buffer_inr": Decimal("15"),
        "settlement_lag_business_days": 2,
    }
    fields.update(overrides)
    return RebalanceHurdleInput(**fields)


def test_rebalance_only_when_improvement_strictly_clears_all_hurdles():
    result = evaluate_rebalance_hurdle(_input())
    assert result.action is RebalanceAction.REBALANCE
    assert result.total_hurdle_inr == Decimal("80")
    assert result.net_expected_improvement_inr == Decimal("45")
    assert result.paper_only and not result.orders_authorized
    assert len(result.evidence_sha256) == 64


@pytest.mark.parametrize("benefit", ["80", "79", "0", "-5"])
def test_hold_when_benefit_is_at_or_below_cost_settlement_and_uncertainty(benefit):
    result = evaluate_rebalance_hurdle(
        _input(expected_improvement_inr=Decimal(benefit)))
    assert result.action is RebalanceAction.HOLD
    assert "BENEFIT_DOES_NOT_CLEAR_COST_AND_SETTLEMENT_HURDLE" in result.reasons
    if Decimal(benefit) <= 0:
        assert "NO_POSITIVE_EXPECTED_IMPROVEMENT" in result.reasons


def test_every_cost_component_must_be_explicitly_supplied():
    with pytest.raises(TypeError):
        RebalanceHurdleInput(
            decision_id="x", as_of=datetime.now(timezone.utc), source_id="x",
            source_snapshot_sha256="a" * 64, expected_improvement_inr=10,
            transaction_cost_inr=1, settlement_opportunity_cost_inr=0,
            exit_load_and_tax_inr=0, settlement_lag_business_days=0,
        )


def test_negative_cost_or_naive_clock_is_rejected():
    with pytest.raises(RebalanceHurdleError, match="non-negative"):
        _input(transaction_cost_inr=Decimal("-1"))
    with pytest.raises(RebalanceHurdleError, match="timezone-aware"):
        _input(as_of=datetime(2026, 12, 1))
    with pytest.raises(RebalanceHurdleError, match="no later than as_of"):
        _input(source_available_at=datetime(2026, 12, 1, 9, 1, tzinfo=timezone.utc))


def test_evidence_digest_binds_each_cost_and_source_snapshot():
    initial = evaluate_rebalance_hurdle(_input())
    changed = evaluate_rebalance_hurdle(_input(settlement_opportunity_cost_inr=Decimal("21")))
    assert initial.evidence_sha256 != changed.evidence_sha256
    changed_source = evaluate_rebalance_hurdle(_input(source_snapshot_sha256="b" * 64))
    assert initial.evidence_sha256 != changed_source.evidence_sha256
