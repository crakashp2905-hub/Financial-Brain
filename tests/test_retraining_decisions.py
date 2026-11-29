from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.learning.retraining_decisions import (
    RetrainingDecisionError, RetrainingDecisionLedger, RetrainingTrigger,
)


NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
DATA = "a" * 64
PROTOCOL = "b" * 64
EVIDENCE = "c" * 64


def scheduled(decision_id="schedule-1", *, trigger_ref="weekly-slot-1", time=NOW):
    return RetrainingTrigger(decision_id, "alpha-family-v1", "SCHEDULED", trigger_ref,
                             time, time - timedelta(days=1), DATA, PROTOCOL, EVIDENCE)


def performance(decision_id="performance-1", *, trigger_ref="drift-alert-1", metric=0.7,
                threshold=0.5, time=NOW):
    return RetrainingTrigger(decision_id, "alpha-family-v1", "PERFORMANCE_TRIGGERED", trigger_ref,
                             time, time - timedelta(days=1), DATA, PROTOCOL, EVIDENCE,
                             "calibration_error", metric, "GT", threshold)


def test_scheduled_and_performance_retrains_are_distinct_counted_selections(tmp_path) -> None:
    ledger = RetrainingDecisionLedger(tmp_path / "retraining.sqlite")
    assert ledger.record(scheduled()) is True
    assert ledger.record(performance()) is True
    assert ledger.selection_count("alpha-family-v1") == 2
    assert ledger.selection_count("alpha-family-v1", trigger_kind="SCHEDULED") == 1
    assert ledger.selection_count("alpha-family-v1", trigger_kind="PERFORMANCE_TRIGGERED") == 1
    rows = ledger.events("alpha-family-v1")
    assert [row["trigger_kind"] for row in rows] == ["SCHEDULED", "PERFORMANCE_TRIGGERED"]
    assert [row["sequence"] for row in rows] == [1, 2]
    assert ledger.verify() is True
    ledger.close()


def test_identical_retry_is_idempotent_but_still_counted_once(tmp_path) -> None:
    ledger = RetrainingDecisionLedger(tmp_path / "idempotent.sqlite")
    trigger = scheduled()
    assert ledger.record(trigger) is True
    assert ledger.record(trigger) is False
    assert ledger.selection_count("alpha-family-v1") == 1
    ledger.close()


def test_trigger_cannot_be_reused_for_an_extra_selection(tmp_path) -> None:
    ledger = RetrainingDecisionLedger(tmp_path / "trigger.sqlite")
    ledger.record(scheduled())
    with pytest.raises(RetrainingDecisionError, match="same trigger reference"):
        ledger.record(scheduled("new-id"))
    assert ledger.selection_count("alpha-family-v1") == 1
    ledger.close()


@pytest.mark.parametrize("metric,threshold", [(0.4, 0.5), (0.5, 0.5)])
def test_non_breaching_performance_metric_cannot_schedule_retraining(tmp_path, metric, threshold) -> None:
    ledger = RetrainingDecisionLedger(tmp_path / "threshold.sqlite")
    with pytest.raises(RetrainingDecisionError, match="does not breach"):
        ledger.record(performance(metric=metric, threshold=threshold))
    assert ledger.selection_count("alpha-family-v1") == 0
    ledger.close()


def test_retrain_cutoff_cannot_include_future_data_and_schedule_has_no_metric(tmp_path) -> None:
    ledger = RetrainingDecisionLedger(tmp_path / "causality.sqlite")
    future = scheduled(time=NOW - timedelta(days=1))
    future = RetrainingTrigger(future.decision_id, future.policy_family_id, future.trigger_kind,
                               future.trigger_ref, future.requested_at, NOW, DATA, PROTOCOL, EVIDENCE)
    with pytest.raises(RetrainingDecisionError, match="cutoff cannot be after"):
        ledger.record(future)
    invalid = RetrainingTrigger("bad-schedule", "alpha-family-v1", "SCHEDULED", "slot-2",
                                NOW, NOW, DATA, PROTOCOL, EVIDENCE,
                                "metric", 0.9, "GT", 0.5)
    with pytest.raises(RetrainingDecisionError, match="cannot contain performance"):
        ledger.record(invalid)
    ledger.close()


def test_decision_id_conflict_fails_closed(tmp_path) -> None:
    ledger = RetrainingDecisionLedger(tmp_path / "conflict.sqlite")
    ledger.record(scheduled())
    altered = scheduled(time=NOW + timedelta(minutes=1))
    with pytest.raises(RetrainingDecisionError, match="decision ID conflicts"):
        ledger.record(altered)
    assert ledger.selection_count("alpha-family-v1") == 1
    ledger.close()


def test_event_chain_survives_restart_and_detects_tampering(tmp_path) -> None:
    path = tmp_path / "chain.sqlite"
    ledger = RetrainingDecisionLedger(path)
    ledger.record(scheduled())
    ledger.record(performance())
    ledger.close()
    resumed = RetrainingDecisionLedger(path)
    assert resumed.selection_count("alpha-family-v1") == 2
    assert resumed.verify() is True
    resumed.close()
    connection = sqlite3.connect(path)
    connection.execute("DROP TRIGGER retraining_events_no_update")
    connection.execute("UPDATE retraining_selection_events SET event_json='{}' WHERE sequence=1")
    connection.commit()
    connection.close()
    with pytest.raises(RetrainingDecisionError, match="chain is corrupt"):
        RetrainingDecisionLedger(path)


def test_append_only_triggers_reject_update_and_delete(tmp_path) -> None:
    ledger = RetrainingDecisionLedger(tmp_path / "immutable.sqlite")
    ledger.record(scheduled())
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        ledger._con.execute("UPDATE retraining_selection_events SET trigger_kind='OTHER'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        ledger._con.execute("DELETE FROM retraining_selection_events")
    ledger.close()
