from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
import sqlite3

from financial_brain.learning.delayed_feedback import (
    DelayedFeedbackError,
    DelayedFeedbackQueue,
    UnknownOutcomeReason,
)
from financial_brain.learning.trajectory import RewardHorizonSpec, RewardHorizonUnit


NOW = datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc)
RECEIPT = "a" * 64
SOURCE = "b" * 64


def horizon() -> RewardHorizonSpec:
    return RewardHorizonSpec(
        horizon_id="three-session-close",
        unit=RewardHorizonUnit.EXCHANGE_SESSION,
        minimum_elapsed_units=3,
        minimum_delay_seconds=60,
        resolution_event="THIRD_SESSION_CLOSE",
    )


def queue(tmp_path):
    result = DelayedFeedbackQueue(tmp_path / "feedback.sqlite")
    result.enqueue(
        decision_id="d1", arm_id="H003", decision_receipt_sha256=RECEIPT,
        horizon=horizon(), decided_at=NOW,
    )
    return result


def settle(q, *, settlement_id="s1", elapsed=3, event="THIRD_SESSION_CLOSE", at=None):
    return q.settle(
        settlement_id=settlement_id, decision_id="d1", arm_id="H003",
        reward_bps=Decimal("12.5"), matured_at=at or NOW + timedelta(minutes=2),
        elapsed_units=elapsed, resolution_event=event, source_event_sha256=SOURCE,
    )


def test_feedback_is_unscored_until_frozen_horizon_matures(tmp_path):
    q = queue(tmp_path)
    assert q.pending_count() == 1
    assert q.score("H003") is None
    with pytest.raises(DelayedFeedbackError, match="evaluation horizon"):
        settle(q, elapsed=2)
    with pytest.raises(DelayedFeedbackError, match="resolution"):
        settle(q, event="SECOND_SESSION_CLOSE")
    with pytest.raises(DelayedFeedbackError, match="minimum maturity time"):
        settle(q, at=NOW + timedelta(seconds=30))
    assert q.pending_count() == 1
    assert q.score("H003") is None
    q.close()


def test_mature_feedback_updates_arm_score_exactly_once_and_survives_restart(tmp_path):
    q = queue(tmp_path)
    first, inserted = settle(q)
    assert inserted is True
    assert first.score.settled_count == 1
    assert first.score.cumulative_reward_bps == Decimal("12.5")
    assert first.score.mean_reward_bps == Decimal("12.5")
    assert q.pending_count() == 0
    same, inserted = settle(q)
    assert inserted is False
    assert same.settlement_sha256 == first.settlement_sha256
    assert q.score("H003").settled_count == 1
    assert q.verify() is True
    q.close()

    reopened = DelayedFeedbackQueue(tmp_path / "feedback.sqlite")
    score = reopened.score("H003")
    assert score is not None and score.settled_count == 1
    assert score.cumulative_reward_bps == Decimal("12.5")
    assert reopened.pending_count() == 0
    assert reopened.verify() is True
    reopened.close()


def test_settlement_identity_is_immutable_and_each_decision_settles_once(tmp_path):
    q = queue(tmp_path)
    settle(q)
    with pytest.raises(DelayedFeedbackError, match="conflicts"):
        q.settle(
            settlement_id="s1", decision_id="d1", arm_id="H003",
            reward_bps=Decimal("13"), matured_at=NOW + timedelta(minutes=2),
            elapsed_units=3, resolution_event="THIRD_SESSION_CLOSE",
            source_event_sha256=SOURCE,
        )
    with pytest.raises(sqlite3.IntegrityError):
        settle(q, settlement_id="s2")
    q.close()


def test_decision_receipt_and_horizon_are_required(tmp_path):
    q = DelayedFeedbackQueue(tmp_path / "feedback.sqlite")
    with pytest.raises(DelayedFeedbackError, match="SHA-256"):
        q.enqueue(
            decision_id="d1", arm_id="H003", decision_receipt_sha256="bad",
            horizon=horizon(), decided_at=NOW,
        )
    assert q.pending_count() == 0
    q.close()


@pytest.mark.parametrize("reason", list(UnknownOutcomeReason))
def test_missing_censored_or_invalid_outcome_is_unknown_not_a_reward(tmp_path, reason):
    q = queue(tmp_path)
    first, inserted = q.mark_unknown(
        decision_id="d1", reason=reason, observed_at=NOW + timedelta(days=1),
        source_event_sha256=SOURCE,
    )
    assert inserted is True
    assert first.status == "UNKNOWN"
    assert first.reason is reason
    assert q.pending_count() == 0
    assert q.unknown_count() == 1
    assert q.score("H003") is None
    replay, inserted = q.mark_unknown(
        decision_id="d1", reason=reason, observed_at=NOW + timedelta(days=1),
        source_event_sha256=SOURCE,
    )
    assert inserted is False and replay == first
    with pytest.raises(DelayedFeedbackError, match="terminal"):
        settle(q)
    assert q.score("H003") is None
    assert q.verify() is True
    q.close()


def test_unknown_outcome_identity_cannot_be_reclassified(tmp_path):
    q = queue(tmp_path)
    q.mark_unknown(
        decision_id="d1", reason=UnknownOutcomeReason.MISSING,
        observed_at=NOW + timedelta(days=1), source_event_sha256=SOURCE,
    )
    with pytest.raises(DelayedFeedbackError, match="immutable"):
        q.mark_unknown(
            decision_id="d1", reason=UnknownOutcomeReason.INVALID,
            observed_at=NOW + timedelta(days=1), source_event_sha256=SOURCE,
        )
    q.close()
