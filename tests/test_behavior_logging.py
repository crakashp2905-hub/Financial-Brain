from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.learning.behavior_logging import (
    BehaviorLoggingError,
    BehaviorPolicyLoggingReceipt,
    probability_distribution_sha256,
)


DECISION_AT = datetime(2026, 11, 1, 9, 15, tzinfo=timezone.utc)
PROBS = {"HOLD": 0.7, "ENTER": 0.3}


def receipt(**changes):
    fields = {
        "decision_id": "decision-1",
        "behavior_policy_id": "behavior-v1",
        "behavior_policy_version": "v1",
        "decision_at": DECISION_AT,
        "logged_at": DECISION_AT,
        "probabilities_sha256": probability_distribution_sha256(PROBS),
        "source_event_sha256": "a" * 64,
    }
    fields.update(changes)
    return BehaviorPolicyLoggingReceipt(**fields)


def test_receipt_binds_decision_distribution_timestamps_and_source_event():
    value = receipt()
    assert value.validates(decision_id="decision-1", probabilities=PROBS,
                           decision_at=DECISION_AT, source_event_sha256="a" * 64)
    assert not value.validates(decision_id="decision-2", probabilities=PROBS)
    assert not value.validates(decision_id="decision-1", probabilities={"HOLD": 0.6, "ENTER": 0.4})
    assert not value.validates(decision_id="decision-1", probabilities=PROBS,
                               decision_at=DECISION_AT, source_event_sha256="b" * 64)


def test_propensity_receipt_cannot_be_backfilled_after_decision():
    with pytest.raises(BehaviorLoggingError, match="no later than decision time"):
        receipt(logged_at=DECISION_AT + timedelta(milliseconds=1))

