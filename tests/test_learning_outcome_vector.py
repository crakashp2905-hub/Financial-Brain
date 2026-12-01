from decimal import Decimal

import pytest

from financial_brain.learning.outcome_vector import LearningOutcomeVector, OutcomeVectorError


def vector(**changes):
    fields = {
        "window_id": "session-2026-11-30",
        "gross_return": Decimal("0.014"),
        "posted_and_execution_cost_return": Decimal("0.002"),
        "net_return": Decimal("0.012"),
        "matched_benchmark_return": Decimal("0.005"),
        "downside_utility": Decimal("-0.003"),
        "constraint_violation_ids": (),
        "estimation_confidence": Decimal("0.91"),
        "accounting_reconciled": True,
        "benchmark_matched": True,
        "external_flows_adjusted": True,
        "evidence_sha256": "a" * 64,
    }
    fields.update(changes)
    return LearningOutcomeVector(**fields)


def test_vector_keeps_economic_and_risk_metrics_separate():
    result = vector()
    record = result.as_record()
    assert result.net_alpha == Decimal("0.007")
    assert result.hard_constraints_pass is True
    assert record["gross_return"] == "0.014"
    assert record["net_return"] == "0.012"
    assert record["net_alpha"] == "0.007"
    assert record["downside_utility"] == "-0.003"
    assert record["estimation_confidence"] == "0.91"
    assert len(record["record_sha256"]) == 64


def test_constraint_violations_are_not_hidden_inside_utility():
    result = vector(constraint_violation_ids=("MAX_DRAWDOWN", "MARGIN_LIMIT"))
    assert result.hard_constraints_pass is False
    assert result.downside_utility == Decimal("-0.003")
    assert result.as_record()["constraint_violation_ids"] == ("MAX_DRAWDOWN", "MARGIN_LIMIT")


@pytest.mark.parametrize("changes, message", [
    ({"net_return": Decimal("0.013")}, "equal net return"),
    ({"posted_and_execution_cost_return": Decimal("-0.001")}, "non-negative deduction"),
    ({"estimation_confidence": Decimal("1.01")}, r"\[0, 1\]"),
    ({"accounting_reconciled": False}, "reconciled accounting"),
    ({"benchmark_matched": False}, "matched benchmark"),
    ({"external_flows_adjusted": False}, "flow-adjusted"),
    ({"constraint_violation_ids": ("DRAWDOWN", "DRAWDOWN")}, "unique"),
    ({"evidence_sha256": "bad"}, "SHA-256"),
    ({"downside_utility": Decimal("NaN")}, "finite"),
])
def test_inconsistent_or_weakly_evidenced_vectors_fail_closed(changes, message):
    with pytest.raises(OutcomeVectorError, match=message):
        vector(**changes)
