import pytest

from financial_brain.portfolio.execution_evidence import (
    ExecutionEvidenceError,
    is_execution_fill,
    require_executable_fill,
)


@pytest.mark.parametrize("label", ["MARK_ONLY", "STALE_LAST_GOOD", "STALE_QUOTE", "VALUATION_ONLY"])
def test_valuation_and_stale_quote_labels_are_not_execution_fills(label):
    event = {"event_kind": "FILL", "metadata": {"execution_evidence": label}}

    assert not is_execution_fill(event)
    with pytest.raises(ExecutionEvidenceError, match="valuation-only or stale"):
        require_executable_fill("FILL", "LOCAL_PAPER", event["metadata"])


@pytest.mark.parametrize("flag", ["valuation_only", "valuation_estimate_only", "stale_last_good"])
def test_valuation_flags_are_not_execution_fills(flag):
    event = {"event_kind": "FILL", "metadata": {flag: True}}

    assert not is_execution_fill(event)


def test_marks_and_unresolved_positions_never_count_as_execution_fills():
    assert not is_execution_fill({"event_kind": "MARK"})
    assert not is_execution_fill({"event_kind": "UNRESOLVED_POSITION"})


def test_normal_local_simulated_and_broker_receipt_fills_remain_classifiable():
    assert is_execution_fill({"event_kind": "FILL", "metadata": {"execution_evidence": "SIMULATED"}})
    require_executable_fill("FILL", "BROKER_EXECUTION_RECEIPT", {})

