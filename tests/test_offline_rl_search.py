from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

from financial_brain.learning.offline_rl_search import (
    FrozenOfflineRLSearchPlan,
    OfflineRLSearchError,
    OfflineRLSearchLedger,
)


FROZEN = datetime(2026, 11, 30, 9, tzinfo=timezone.utc)
CONFIGS = ("1" * 64, "2" * 64)


def plan(**changes):
    values = {
        "plan_id": "iql-grid-v1",
        "config_sha256s": CONFIGS,
        "train_dataset_sha256": "a" * 64,
        "validation_dataset_sha256": "b" * 64,
        "frozen_at": FROZEN,
        "seed": 17,
    }
    values.update(changes)
    return FrozenOfflineRLSearchPlan(**values)


def test_fixed_budget_requires_all_train_and_validation_results_and_preserves_failures(tmp_path):
    ledger = OfflineRLSearchLedger(tmp_path / "offline-search.sqlite", plan())
    try:
        assert ledger.complete() is False
        ledger.record(event_id="e1", config_sha256=CONFIGS[0], stage="TRAIN", outcome="FAILED",
                      failure_reason="numerical instability", occurred_at=FROZEN + timedelta(minutes=1))
        ledger.record(event_id="e2", config_sha256=CONFIGS[0], stage="VALIDATION", outcome="SUCCESS",
                      metric=0.03, occurred_at=FROZEN + timedelta(minutes=2))
        ledger.record(event_id="e3", config_sha256=CONFIGS[1], stage="TRAIN", outcome="SUCCESS",
                      metric=0.01, occurred_at=FROZEN + timedelta(minutes=3))
        assert ledger.complete() is False
        ledger.record(event_id="e4", config_sha256=CONFIGS[1], stage="VALIDATION", outcome="FAILED",
                      failure_reason="unsupported action rate exceeded gate",
                      occurred_at=FROZEN + timedelta(minutes=4))
        assert ledger.complete() is True
        assert ledger.verify() is True
        events = ledger.events()
        assert len(events) == 4
        assert events[0]["outcome"] == "FAILED"
        assert events[0]["failure_reason"] == "numerical instability"
    finally:
        ledger.close()


@pytest.mark.parametrize("kwargs, message", [
    ({"stage": "TEST", "outcome": "SUCCESS", "metric": 1.0}, "only TRAIN and VALIDATION"),
    ({"stage": "VALIDATION", "outcome": "FAILED"}, "failure reason"),
    ({"stage": "TRAIN", "outcome": "SUCCESS"}, "requires a finite stage metric"),
])
def test_disallowed_stage_and_unrecorded_failures_rejected(tmp_path, kwargs, message):
    ledger = OfflineRLSearchLedger(tmp_path / "search.sqlite", plan())
    try:
        defaults = {"event_id": "e1", "config_sha256": CONFIGS[0],
                    "occurred_at": FROZEN + timedelta(minutes=1)}
        with pytest.raises(OfflineRLSearchError, match=message):
            ledger.record(**defaults, **kwargs)
    finally:
        ledger.close()


def test_configuration_budget_duplicates_and_post_freeze_timestamps_rejected(tmp_path):
    ledger = OfflineRLSearchLedger(tmp_path / "search.sqlite", plan())
    try:
        with pytest.raises(OfflineRLSearchError, match="outside the frozen"):
            ledger.record(event_id="extra", config_sha256="3" * 64, stage="TRAIN",
                          outcome="SUCCESS", metric=1.0, occurred_at=FROZEN + timedelta(minutes=1))
        with pytest.raises(OfflineRLSearchError, match="predate"):
            ledger.record(event_id="early", config_sha256=CONFIGS[0], stage="TRAIN",
                          outcome="SUCCESS", metric=1.0, occurred_at=FROZEN - timedelta(seconds=1))
        ledger.record(event_id="one", config_sha256=CONFIGS[0], stage="TRAIN", outcome="SUCCESS",
                      metric=1.0, occurred_at=FROZEN + timedelta(seconds=1))
        with pytest.raises(OfflineRLSearchError, match="duplicate event"):
            ledger.record(event_id="two", config_sha256=CONFIGS[0], stage="TRAIN", outcome="FAILED",
                          failure_reason="retry", occurred_at=FROZEN + timedelta(seconds=2))
    finally:
        ledger.close()


def test_plan_is_immutable_and_hash_chain_verifies(tmp_path):
    path = tmp_path / "search.sqlite"
    ledger = OfflineRLSearchLedger(path, plan())
    ledger.record(event_id="one", config_sha256=CONFIGS[0], stage="TRAIN", outcome="SUCCESS",
                  metric=1.0, occurred_at=FROZEN + timedelta(seconds=1))
    assert ledger.verify() is True
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        ledger._con.execute("DELETE FROM offline_rl_search_events WHERE event_id='one'")
    with pytest.raises(OfflineRLSearchError, match="different frozen search plan"):
        OfflineRLSearchLedger(path, plan(plan_id="different-search"))
    ledger.close()


def test_plan_requires_unique_config_budget_and_distinct_train_validation():
    with pytest.raises(OfflineRLSearchError, match="fixed unique"):
        plan(config_sha256s=(CONFIGS[0], CONFIGS[0]))
    with pytest.raises(OfflineRLSearchError, match="must be distinct"):
        plan(validation_dataset_sha256="a" * 64)
