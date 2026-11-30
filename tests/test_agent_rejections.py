from dataclasses import replace

import pytest

from financial_brain.agents.rejections import (
    RejectionCode,
    ResearchGateError,
    ResearchGateInputs,
    evaluate_research_gate,
)

H = "a" * 64


def inputs() -> ResearchGateInputs:
    return ResearchGateInputs(50, 30, False, True, True, 22, 5, True, H)


def test_research_gate_accepts_only_when_all_gates_pass():
    result = evaluate_research_gate(inputs())
    assert result.eligible
    assert result.rejection_codes == ()
    assert result.evidence_sha256 == H


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("effective_sample_size", 10, RejectionCode.INSUFFICIENT_SAMPLE),
    ("leakage_detected", True, RejectionCode.LEAKAGE_DETECTED),
    ("data_fresh", False, RejectionCode.STALE_DATA),
    ("rights_allowed", None, RejectionCode.MISSING_RIGHTS),
    ("rights_allowed", False, RejectionCode.MISSING_RIGHTS),
    ("expected_cost_bps", 22, RejectionCode.EXCESSIVE_COST),
    ("action_safe", False, RejectionCode.UNSAFE_ACTION),
])
def test_each_failed_gate_has_a_stable_reason_code(field, value, reason):
    result = evaluate_research_gate(replace(inputs(), **{field: value}))
    assert not result.eligible
    assert reason in result.rejection_codes


def test_research_gate_reports_all_failed_reasons_in_stable_order():
    bad = ResearchGateInputs(0, 30, True, False, None, 5, 10, False, H)
    result = evaluate_research_gate(bad)
    assert result.rejection_codes == tuple(RejectionCode)


@pytest.mark.parametrize("kwargs", [
    {"minimum_sample_size": 0},
    {"effective_sample_size": float("nan")},
    {"effective_sample_size": True},
    {"expected_cost_bps": -1},
    {"expected_gross_edge_bps": False},
    {"evidence_sha256": "not-a-hash"},
    {"data_fresh": None},
])
def test_research_gate_rejects_malformed_evidence_and_metrics(kwargs):
    with pytest.raises(ResearchGateError):
        replace(inputs(), **kwargs)
