from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json

import pytest

from financial_brain.learning.trajectory import (
    EpisodeKey, PropensityStatus, RewardHorizonSpec, RewardHorizonUnit,
    Transition, TransitionEvidence, TransitionRewardEligibility,
)
from financial_brain.learning.trajectory_split import (
    TrajectorySplitConfig,
    TrajectorySplitError,
    split_trajectories,
)


TZ = timezone.utc
TRAIN_END = datetime(2026, 11, 10, tzinfo=TZ)
VALIDATION_START = datetime(2026, 11, 12, tzinfo=TZ)
VALIDATION_END = datetime(2026, 11, 20, tzinfo=TZ)
TEST_START = datetime(2026, 11, 22, tzinfo=TZ)
TEST_END = datetime(2026, 12, 1, tzinfo=TZ)


def config(**changes):
    values = {
        "train_end_at": TRAIN_END, "validation_start_at": VALIDATION_START,
        "validation_end_at": VALIDATION_END, "test_start_at": TEST_START,
        "test_end_at": TEST_END, "embargo_seconds": 86_400,
    }
    values.update(changes)
    return TrajectorySplitConfig(**values)


def row(day, *, maturity_day=None, account="paper-account", session=None,
        evidence=TransitionEvidence.LOCAL_PAPER):
    decision = datetime.combine(date(2026, 11, day), time(10), tzinfo=TZ)
    matured = datetime.combine(date(2026, 11, maturity_day or day), time(16), tzinfo=TZ)
    session_id = session or f"nse-session-{day}"
    return Transition(
        EpisodeKey("split-v1", "NSE:INFY", session_id, "strategy-v1",
                   "behavior-v1", account, f"ep-{day}-{account}"),
        f"d-{day}-{account}", decision, decision, decision + timedelta(seconds=1),
        {"day": float(day)}, ("CASH", "LONG"), "LONG",
        PropensityStatus.UNAVAILABLE, None, "RESOLVED", None, float(day),
        {"day": float(day + 1)}, matured + timedelta(seconds=1), True,
        evidence, "a" * 64, f"{day:064x}",
        reward_horizon=RewardHorizonSpec("daily", RewardHorizonUnit.EXCHANGE_SESSION,
                                         1, 1, "SESSION_CLOSE"),
        reward_elapsed_units=1, reward_resolution_event="SESSION_CLOSE",
        reward_matured_at=matured,
    )


def receipt(item, *, eligible=True):
    blockers = [] if eligible else ["RIGHTS_MISSING"]
    payload = json.dumps({
        "decision_id": item.decision_id, "transition_sha256": item.row_sha256,
        "eligible": eligible, "blockers": blockers,
        "observed_quote_coverage": 1.0, "quote_evidence_sha256": "f" * 64,
    }, sort_keys=True, separators=(",", ":")).encode()
    return TransitionRewardEligibility(
        item.decision_id, item.row_sha256, eligible, tuple(blockers), 1.0,
        "f" * 64, payload, hashlib.sha256(payload).hexdigest(),
    )


def test_time_split_embargoes_overlapping_rewards_and_isolates_correlated_groups():
    rows = tuple(row(day) for day in range(1, 30))
    groups = {
        "d-9-paper-account": "linked-train-validation-event",
        "d-12-paper-account": "linked-train-validation-event",
    }
    # Day 8 matures on the embargo boundary for validation; day 19 matures on the
    # test embargo boundary. Both labels must be removed.
    rows = tuple(row(day, maturity_day=12 if day == 8 else 22 if day == 19 else None)
                 for day in range(1, 30))
    result = split_trajectories(
        rows, reward_eligibility=tuple(receipt(item) for item in rows),
        config=config(), event_group_by_decision=groups,
    )
    assert {item.action_decision_ts.date().day for item in result.train} <= set(range(1, 8))
    assert all(12 <= item.action_decision_ts.date().day < 19 for item in result.validation)
    assert all(22 <= item.action_decision_ts.date().day < 30 for item in result.test)
    assert "d-8-paper-account" not in {item.decision_id for item in result.train}
    assert "d-19-paper-account" not in {item.decision_id for item in result.validation}
    assert "d-9-paper-account" not in {item.decision_id for item in result.train}
    assert "d-12-paper-account" in {item.decision_id for item in result.validation}
    assert any(item.reason == "CORRELATED_EVENT_GROUP_ASSIGNED_TO_LATER_SPLIT"
               and item.transition.decision_id == "d-9-paper-account" for item in result.purged)
    groups_by_split = [
        {result.group_by_decision[item.decision_id] for item in values}
        for values in (result.train, result.validation, result.test)
    ]
    assert not (groups_by_split[0] & groups_by_split[1]
                or groups_by_split[0] & groups_by_split[2]
                or groups_by_split[1] & groups_by_split[2])


def test_default_session_group_blocks_cross_account_rows_from_splitting():
    rows = (
        row(9, account="paper-a", session="shared-session"),
        row(12, account="paper-b", session="shared-session"),
        *(row(day) for day in (1, 2, 3, 4, 5, 6, 13, 14, 15, 16, 17, 18, 23, 24, 25, 26, 27)),
    )
    result = split_trajectories(
        rows, reward_eligibility=tuple(receipt(item) for item in rows), config=config(),
    )
    train_ids = {item.decision_id for item in result.train}
    validation_ids = {item.decision_id for item in result.validation}
    assert "d-9-paper-a" not in train_ids
    assert "d-12-paper-b" in validation_ids


def test_missing_receipt_fixture_and_invalid_boundaries_fail_closed():
    rows = tuple(row(day) for day in (1, 2, 3, 4, 5, 6, 13, 14, 15, 16, 17, 18, 23, 24, 25))
    with pytest.raises(TrajectorySplitError, match="exactly one"):
        split_trajectories(rows, reward_eligibility=tuple(receipt(item) for item in rows[:-1]),
                           config=config())
    with pytest.raises(TrajectorySplitError, match="ordered"):
        config(validation_start_at=datetime(2026, 11, 9, tzinfo=TZ))
    synthetic = row(19, evidence=TransitionEvidence.DETERMINISTIC_FIXTURE)
    fixture_rows = (*rows, synthetic)
    with pytest.raises(TrajectorySplitError, match="synthetic/fixture"):
        split_trajectories(fixture_rows,
                           reward_eligibility=tuple(receipt(item) for item in fixture_rows),
                           config=config())


def test_split_requires_each_partition_after_purging():
    rows = tuple(row(day) for day in (1, 2, 3, 4, 5, 6, 13, 14, 15, 16, 17, 18))
    with pytest.raises(TrajectorySplitError, match="left one or more"):
        split_trajectories(rows, reward_eligibility=tuple(receipt(item) for item in rows),
                           config=config())

