from datetime import datetime, timedelta, timezone
import hashlib
import json
import sqlite3

import pytest

from financial_brain.learning.policy_freeze import (
    PolicyFreezeError,
    PolicyFreezeStore,
    PolicySessionFreeze,
)

NOW = datetime(2026, 11, 29, 3, 45, tzinfo=timezone.utc)
FROZEN_AT = NOW - timedelta(seconds=1)
H = "a" * 64


def snapshot(**changes):
    values = {
        "session_id": "nse-2026-11-29",
        "cohort_id": "cohort-2026-11-29",
        "policy_id": "policy-v1",
        "artifact_sha256": H,
        "state_definition_sha256": "b" * 64,
        "feature_logic_sha256": "d" * 64,
        "reward_definition_sha256": "c" * 64,
        "decision_clock_sha256": "e" * 64,
        "started_at_utc": NOW,
    }
    values.update(changes)
    return PolicySessionFreeze(**values)


def assert_same(store, snap):
    store.assert_unchanged(snap.session_id, cohort_id=snap.cohort_id, policy_id=snap.policy_id,
                           artifact_sha256=snap.artifact_sha256,
                           state_definition_sha256=snap.state_definition_sha256,
                           feature_logic_sha256=snap.feature_logic_sha256,
                           reward_definition_sha256=snap.reward_definition_sha256,
                           decision_clock_sha256=snap.decision_clock_sha256)


def _store(path):
    return PolicyFreezeStore(path, clock=lambda: FROZEN_AT)


def test_freeze_window_persists_and_reopens_with_exact_policy_identity(tmp_path):
    path = tmp_path / "freeze.sqlite"
    store = _store(path)
    frozen = snapshot()
    assert store.freeze(frozen)
    assert not store.freeze(frozen)
    assert_same(store, frozen)
    assert store.verify()
    store.close()

    reopened = _store(path)
    assert_same(reopened, frozen)
    assert reopened.verify()
    reopened.close()


@pytest.mark.parametrize("field", [
    "cohort_id", "policy_id", "artifact_sha256", "state_definition_sha256",
    "feature_logic_sha256", "reward_definition_sha256", "decision_clock_sha256",
])
def test_freeze_window_rejects_policy_mutation_during_session(tmp_path, field):
    store = _store(tmp_path / "freeze.sqlite")
    frozen = snapshot()
    store.freeze(frozen)
    changed = {
        "cohort_id": "other-cohort",
        "policy_id": "policy-v2",
        "artifact_sha256": "d" * 64,
        "state_definition_sha256": "e" * 64,
        "feature_logic_sha256": "f" * 64,
        "reward_definition_sha256": "f" * 64,
        "decision_clock_sha256": "1" * 64,
    }[field]
    actual = {"cohort_id": frozen.cohort_id, "policy_id": frozen.policy_id,
              "artifact_sha256": frozen.artifact_sha256,
              "state_definition_sha256": frozen.state_definition_sha256,
              "feature_logic_sha256": frozen.feature_logic_sha256,
              "reward_definition_sha256": frozen.reward_definition_sha256,
              "decision_clock_sha256": frozen.decision_clock_sha256}
    actual[field] = changed
    with pytest.raises(PolicyFreezeError, match="changed during session"):
        store.assert_unchanged(frozen.session_id, **actual)
    with pytest.raises(PolicyFreezeError, match="conflicting frozen policy identity"):
        store.freeze(snapshot(**{field: changed}))
    store.close()


def test_freeze_requires_session_record_and_valid_aware_sha_inputs(tmp_path):
    store = _store(tmp_path / "freeze.sqlite")
    with pytest.raises(PolicyFreezeError, match="no frozen policy identity"):
        store.assert_unchanged("missing", cohort_id="cohort", policy_id="policy-v1",
                               artifact_sha256=H, state_definition_sha256=H,
                               feature_logic_sha256=H, reward_definition_sha256=H,
                               decision_clock_sha256=H)
    with pytest.raises(PolicyFreezeError, match="timezone-aware"):
        snapshot(started_at_utc=datetime(2026, 11, 29, 3, 45))
    with pytest.raises(PolicyFreezeError, match="lowercase SHA-256"):
        snapshot(artifact_sha256="bad")
    store.close()


def test_freeze_rows_are_immutable(tmp_path):
    store = _store(tmp_path / "freeze.sqlite")
    frozen = snapshot()
    store.freeze(frozen)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        store._con.execute("UPDATE policy_session_freezes SET policy_id='policy-v2' WHERE session_id=?",
                           [frozen.session_id])
    assert store.verify()
    store.close()


def test_freeze_must_precede_first_eligible_session(tmp_path):
    store = PolicyFreezeStore(tmp_path / "freeze.sqlite", clock=lambda: NOW + timedelta(seconds=1))
    with pytest.raises(PolicyFreezeError, match="before the first eligible session"):
        store.freeze(snapshot())
    assert store.verify()
    store.close()


def test_all_sessions_in_a_cohort_share_the_same_frozen_policy_and_clock(tmp_path):
    store = _store(tmp_path / "freeze.sqlite")
    first = snapshot()
    assert store.freeze(first)
    assert store.freeze(snapshot(session_id="nse-2026-11-30"))
    with pytest.raises(PolicyFreezeError, match="cohort already has a conflicting"):
        store.freeze(snapshot(session_id="nse-2026-12-01", decision_clock_sha256="f" * 64))
    assert store.verify()
    store.close()


def test_legacy_session_freezes_remain_verifiable_but_cannot_authorize_new_evaluation(tmp_path):
    path = tmp_path / "legacy-freeze.sqlite"
    connection = sqlite3.connect(path)
    connection.execute("""CREATE TABLE policy_session_freezes (
        session_id TEXT PRIMARY KEY, policy_id TEXT NOT NULL, artifact_sha256 TEXT NOT NULL,
        state_definition_sha256 TEXT NOT NULL, reward_definition_sha256 TEXT NOT NULL,
        started_at_utc TEXT NOT NULL, snapshot_sha256 TEXT NOT NULL)""")
    legacy_body = {
        "session_id": "legacy-session", "policy_id": "policy-v1", "artifact_sha256": H,
        "state_definition_sha256": "b" * 64, "reward_definition_sha256": "c" * 64,
        "started_at_utc": NOW.isoformat().replace("+00:00", "Z"),
    }
    encoded = json.dumps(legacy_body, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False)
    connection.execute("INSERT INTO policy_session_freezes VALUES (?,?,?,?,?,?,?)", (
        legacy_body["session_id"], legacy_body["policy_id"], legacy_body["artifact_sha256"],
        legacy_body["state_definition_sha256"], legacy_body["reward_definition_sha256"],
        legacy_body["started_at_utc"], hashlib.sha256(encoded.encode()).hexdigest(),
    ))
    connection.commit()
    connection.close()

    store = _store(path)
    assert store.verify()
    with pytest.raises(PolicyFreezeError, match="legacy session freeze lacks"):
        store.assert_unchanged("legacy-session", cohort_id="cohort", policy_id="policy-v1",
                               artifact_sha256=H, state_definition_sha256="b" * 64,
                               feature_logic_sha256="d" * 64, reward_definition_sha256="c" * 64,
                               decision_clock_sha256="e" * 64)
    store.close()
