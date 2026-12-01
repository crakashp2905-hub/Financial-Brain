from decimal import Decimal

import pytest

from financial_brain.learning.benchmark_objective import (
    BenchmarkObjective,
    BenchmarkObjectiveError,
)


def objective(**changes):
    values = {
        "window_id": "session-2026-11-30",
        "portfolio_net_return": Decimal("0.012"),
        "matched_benchmark_return": Decimal("0.005"),
        "risk_penalty": Decimal("0.002"),
        "portfolio_return_is_net": True,
        "benchmark_return_is_matched": True,
        "evidence_sha256": "a" * 64,
    }
    values.update(changes)
    return BenchmarkObjective(**values)


def test_net_alpha_and_risk_utility_are_separate_and_penalty_applies_once():
    result = objective()
    assert result.net_alpha == Decimal("0.007")
    assert result.risk_adjusted_utility == Decimal("0.005")
    record = result.as_record()
    assert record["net_alpha"] == "0.007"
    assert record["risk_adjusted_utility"] == "0.005"
    assert record["benchmark_excess_deducted_once"] is True
    assert record["risk_penalty_applied_once"] is True
    assert len(record["record_sha256"]) == 64


@pytest.mark.parametrize("changes, message", [
    ({"portfolio_return_is_net": False}, "after-cost"),
    ({"benchmark_return_is_matched": False}, "matched"),
    ({"benchmark_already_deducted": True}, "pre-adjusted"),
    ({"risk_penalty_already_embedded": True}, "embedded"),
    ({"evidence_sha256": "bad"}, "SHA-256"),
    ({"risk_penalty": Decimal("NaN")}, "finite"),
])
def test_ambiguous_or_double_counted_objective_fails_closed(changes, message):
    with pytest.raises(BenchmarkObjectiveError, match=message):
        objective(**changes)


def test_negative_benchmark_excess_remains_an_economic_loss():
    result = objective(portfolio_net_return=Decimal("0.001"),
                       matched_benchmark_return=Decimal("0.004"),
                       risk_penalty=Decimal("0"))
    assert result.net_alpha == Decimal("-0.003")
    assert result.risk_adjusted_utility == Decimal("-0.003")
