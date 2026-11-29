from datetime import datetime, timezone
import sqlite3

import pytest

from financial_brain.learning.policy_freeze import (
    PolicyFreezeError,
    PolicyFreezeStore,
    PolicySessionFreeze,
)

NOW = datetime(2026, 11, 29, 3, 45, tzinfo=timezone.utc)
H = "a" * 64


def snapshot(**changes):
    values = {
        "session_id": "nse-2026-11-29",
        "policy_id": "policy-v1",
        "artifact_sha256": H,
        "state_definition_sha256": "b" * 64,
        "reward_definition_sha256": "c" * 64,
        "started_at_utc": NOW,
    }
    values.update(changes)
    return PolicySessionFreeze(**values)


def assert_same(store, snap):
    store.assert_unchanged(snap.session_id, policy_id=snap.policy_id,
                           artifact_sha256=snap.artifact_sha256,
                           state_definition_sha256=snap.state_definition_sha256,
                           reward_definition_sha256=snap.reward_definition_sha256)


def test_freeze_window_persists_and_reopens_with_exact_policy_identity(tmp_path):
    path = tmp_path / "freeze.sqlite"
    store = PolicyFreezeStore(path)
    frozen = snapshot()
    assert store.freeze(frozen)
    assert not store.freeze(frozen)
    assert_same(store, frozen)
    assert store.verify()
    store.close()

    reopened = PolicyFreezeStore(path)
    assert_same(reopened, frozen)
    assert reopened.verify()
    reopened.close()


@pytest.mark.parametrize("field", [
    "policy_id", "artifact_sha256", "state_definition_sha256", "reward_definition_sha256",
])
def test_freeze_window_rejects_policy_mutation_during_session(tmp_path, field):
    store = PolicyFreezeStore(tmp_path / "freeze.sqlite")
    frozen = snapshot()
    store.freeze(frozen)
    changed = {
        "policy_id": "policy-v2",
        "artifact_sha256": "d" * 64,
        "state_definition_sha256": "e" * 64,
        "reward_definition_sha256": "f" * 64,
    }[field]
    actual = {"policy_id": frozen.policy_id, "artifact_sha256": frozen.artifact_sha256,
              "state_definition_sha256": frozen.state_definition_sha256,
              "reward_definition_sha256": frozen.reward_definition_sha256}
    actual[field] = changed
    with pytest.raises(PolicyFreezeError, match="changed during session"):
        store.assert_unchanged(frozen.session_id, **actual)
    with pytest.raises(PolicyFreezeError, match="conflicting frozen policy identity"):
        store.freeze(snapshot(**{field: changed}))
    store.close()


def test_freeze_requires_session_record_and_valid_aware_sha_inputs(tmp_path):
    store = PolicyFreezeStore(tmp_path / "freeze.sqlite")
    with pytest.raises(PolicyFreezeError, match="no frozen policy identity"):
        store.assert_unchanged("missing", policy_id="policy-v1", artifact_sha256=H,
                               state_definition_sha256=H, reward_definition_sha256=H)
    with pytest.raises(PolicyFreezeError, match="timezone-aware"):
        snapshot(started_at_utc=datetime(2026, 11, 29, 3, 45))
    with pytest.raises(PolicyFreezeError, match="lowercase SHA-256"):
        snapshot(artifact_sha256="bad")
    store.close()


def test_freeze_rows_are_immutable(tmp_path):
    store = PolicyFreezeStore(tmp_path / "freeze.sqlite")
    frozen = snapshot()
    store.freeze(frozen)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        store._con.execute("UPDATE policy_session_freezes SET policy_id='policy-v2' WHERE session_id=?",
                           [frozen.session_id])
    assert store.verify()
    store.close()
