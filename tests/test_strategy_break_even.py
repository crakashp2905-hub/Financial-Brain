from datetime import UTC, datetime, timedelta

import pytest

from financial_brain.research.strategy_break_even import (
    BreakEvenError, BreakEvenStatus, ExecutionCostObservation, evaluate_execution_break_even,
)


def _observations(*, spread: float = 8, slippage: float = 3, impact: float = 2, count: int = 40):
    start = datetime(2025, 1, 1, tzinfo=UTC)
    return tuple(ExecutionCostObservation("NSE:ABC", start + timedelta(days=i),
        start + timedelta(days=i, seconds=1), 1_000_000, 0.02,
        spread, slippage, impact) for i in range(count))


def _evaluate(observations=None, *, gross_alpha: float = 25):
    return evaluate_execution_break_even(
        candidate_id="candidate-break-even-1", instrument_id="NSE:ABC",
        as_of=datetime(2025, 2, 15, tzinfo=UTC), target_notional_inr=1_000_000,
        expected_gross_alpha_bps=gross_alpha, fixed_fee_bps=1,
        statutory_charge_bps=2, borrow_or_carry_bps=0,
        target_minimum_net_alpha_bps=5, observations=observations or _observations(),
        observation_manifest_sha256="a" * 64, gross_alpha_evidence_sha256="b" * 64,
        cost_model_sha256="c" * 64,
    )


def test_break_even_execution_cost_is_measured_at_matched_size_and_participation():
    report = _evaluate()
    assert report.status is BreakEvenStatus.EXECUTION_FEASIBLE
    assert report.maximum_tolerable_variable_execution_cost_bps == pytest.approx(17)
    assert report.measured_variable_execution_cost_p90_bps == pytest.approx(13)
    assert report.break_even_fixed_fee_bps_at_p90 == pytest.approx(5)
    assert report.expected_all_in_cost_p90_inr == pytest.approx(1600)
    assert report.expected_net_alpha_p90_inr == pytest.approx(900)
    assert report.verify_hash()


def test_execution_is_rejected_when_measured_cost_exceeds_break_even_budget():
    report = _evaluate(_observations(spread=15, slippage=5, impact=3))
    assert report.status is BreakEvenStatus.EXECUTION_UNATTAINABLE
    assert report.measured_variable_execution_cost_p90_bps == pytest.approx(23)
    assert report.expected_net_alpha_p90_inr == pytest.approx(-100)


def test_insufficient_matched_cost_history_is_inconclusive_and_zero_budget_is_unattainable():
    assert _evaluate(_observations(count=10)).status is BreakEvenStatus.INCONCLUSIVE
    assert _evaluate(gross_alpha=8).status is BreakEvenStatus.EXECUTION_UNATTAINABLE


def test_future_or_malformed_market_cost_evidence_is_rejected():
    rows = list(_observations())
    rows[0] = ExecutionCostObservation("NSE:ABC", datetime(2025, 2, 16, tzinfo=UTC),
        datetime(2025, 2, 16, tzinfo=UTC), 1_000_000, 0.02, 8, 3, 2)
    with pytest.raises(BreakEvenError, match="after the frozen cutoff"):
        _evaluate(tuple(rows))
    with pytest.raises(BreakEvenError, match="cannot precede"):
        ExecutionCostObservation("NSE:ABC", datetime(2025, 1, 1, tzinfo=UTC),
            datetime(2024, 12, 31, tzinfo=UTC), 1_000_000, 0.02, 8, 3, 2)
