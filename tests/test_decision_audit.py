from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.forward_edge.decision_audit import (
    AsOfDecisionInput,
    DecisionAuditError,
    FrozenDecisionReceipt,
    audit_point_in_time_decision,
    input_manifest_sha256,
)


NOW = datetime(2026, 6, 1, 9, 30, tzinfo=timezone.utc)
STRATEGY = "a" * 64
MODEL = "b" * 64
PARAMETERS = "c" * 64
RISK = "d" * 64


def inputs():
    return (
        AsOfDecisionInput("quote-1", "KITE", NOW - timedelta(seconds=1),
                          {"bid": 99.9, "ask": 100.0}),
        AsOfDecisionInput("risk-1", "PAPER_LEDGER", NOW - timedelta(seconds=2),
                          {"available_cash_inr": 500_000}),
    )


def result():
    return {"action": "BUY", "reason_codes": ["AFTER_COST_EDGE_POSITIVE"],
            "requested_notional_inr": 10_000.0, "confidence": 0.72}


def receipt(data=None):
    observations = inputs() if data is None else data
    manifest = input_manifest_sha256(observations, decision_at_utc=NOW)
    return FrozenDecisionReceipt.create(
        decision_id="decision-1", candidate_id="NIFTY-TEST", decision_at_utc=NOW,
        strategy_sha256=STRATEGY, model_sha256=MODEL, parameters_sha256=PARAMETERS,
        risk_policy_sha256=RISK, input_manifest=manifest, result=result(),
    )


def replay(candidate_id, observed_inputs, decision_at):
    assert candidate_id == "NIFTY-TEST"
    assert decision_at == NOW
    assert all(row["available_at_utc"] <= NOW.isoformat() for row in observed_inputs)
    return result()


def test_same_candidate_and_point_in_time_inputs_reproduce_decision():
    report = audit_point_in_time_decision(
        receipt=receipt(), inputs=inputs(), strategy_sha256=STRATEGY,
        model_sha256=MODEL, parameters_sha256=PARAMETERS, risk_policy_sha256=RISK,
        evaluate=replay,
    )
    assert report["status"] == "REPRODUCED"
    assert report["recorded_decision"]["action"] == report["replayed_decision"]["action"]
    assert report["independent_custody_verified"] is False
    assert report["profitability_claim"] is False
    assert len(report["report_sha256"]) == 64


def test_unavailable_future_information_is_rejected_before_replay():
    future = inputs() + (AsOfDecisionInput(
        "future-result", "NSE", NOW + timedelta(seconds=1), {"close": 101}),)
    with pytest.raises(DecisionAuditError, match="unavailable at decision time"):
        input_manifest_sha256(future, decision_at_utc=NOW)


def test_changed_asof_input_or_policy_identity_does_not_run_the_replay():
    changed = (replace(inputs()[0], payload={"bid": 99.8, "ask": 100.0}), inputs()[1])
    report = audit_point_in_time_decision(
        receipt=receipt(), inputs=changed, strategy_sha256=STRATEGY,
        model_sha256=MODEL, parameters_sha256=PARAMETERS, risk_policy_sha256=RISK,
        evaluate=lambda *_: pytest.fail("mismatched frozen inputs must not be replayed"),
    )
    assert report["status"] == "FROZEN_INPUT_OR_POLICY_MISMATCH"

    report = audit_point_in_time_decision(
        receipt=receipt(), inputs=inputs(), strategy_sha256=STRATEGY,
        model_sha256="e" * 64, parameters_sha256=PARAMETERS, risk_policy_sha256=RISK,
        evaluate=lambda *_: pytest.fail("mismatched model must not be replayed"),
    )
    assert report["status"] == "FROZEN_INPUT_OR_POLICY_MISMATCH"


def test_replay_records_when_recommendation_or_abstention_changes():
    report = audit_point_in_time_decision(
        receipt=receipt(), inputs=inputs(), strategy_sha256=STRATEGY,
        model_sha256=MODEL, parameters_sha256=PARAMETERS, risk_policy_sha256=RISK,
        evaluate=lambda *_: {"action": "NO_TRADE", "reason_codes": ["COST_GATE"],
                             "requested_notional_inr": 0.0, "confidence": 0.0},
    )
    assert report["status"] == "DECISION_MISMATCH"
    assert report["recorded_decision"]["action"] == "BUY"
    assert report["replayed_decision"]["action"] == "NO_TRADE"


def test_receipt_tampering_and_duplicate_input_ids_are_rejected():
    bad_receipt = replace(receipt(), output_sha256="f" * 64)
    with pytest.raises(DecisionAuditError, match="checksum"):
        audit_point_in_time_decision(
            receipt=bad_receipt, inputs=inputs(), strategy_sha256=STRATEGY,
            model_sha256=MODEL, parameters_sha256=PARAMETERS, risk_policy_sha256=RISK,
            evaluate=replay,
        )
    duplicate = inputs() + (inputs()[0],)
    with pytest.raises(DecisionAuditError, match="unique"):
        input_manifest_sha256(duplicate, decision_at_utc=NOW)
