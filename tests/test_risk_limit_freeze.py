from __future__ import annotations

import base64
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from financial_brain.forward_edge.approvals import (
    Approval,
    approval_scope_sha256,
    approval_signed_payload,
)
from financial_brain.learning.risk_limit_freeze import (
    RiskLimitConfiguration,
    RiskLimitFreezeError,
    RiskLimitTrainingStateStore,
    record_risk_limits_for_epoch,
    start_risk_limit_training,
    verify_risk_limit_training_state,
)
from financial_brain.learning.iql import IQLError, IQLTransition, fit_tabular_iql


T0 = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)


def _signed_change(*, training_id: str, previous_sha: str, new_sha: str,
                   epoch: int, private_key: Ed25519PrivateKey,
                   approved_at: datetime = T0 + timedelta(seconds=1)) -> Approval:
    scope = {"training_id": training_id, "previous_limits_sha256": previous_sha,
             "new_limits_sha256": new_sha, "epoch": epoch}
    approval = Approval("TRAINING_RISK_LIMIT_CHANGE", training_id,
                        approval_scope_sha256(scope), "owner-42", "human",
                        approved_at, approved_at + timedelta(hours=1))
    signature = private_key.sign(approval_signed_payload(approval))
    return replace(approval, signature_b64=base64.b64encode(signature).decode())


def test_risk_limits_are_frozen_and_hash_chained_for_training_epochs():
    initial = RiskLimitConfiguration.create({"max_loss": 1000, "gross": 5000})
    state = start_risk_limit_training(training_id="train-1", initial_limits=initial, started_at=T0)
    state = record_risk_limits_for_epoch(state, epoch=0, configuration=initial,
                                         occurred_at=T0 + timedelta(seconds=1))
    state = record_risk_limits_for_epoch(state, epoch=1, configuration=initial,
                                         occurred_at=T0 + timedelta(seconds=2))
    assert verify_risk_limit_training_state(state)
    assert [event.current_limits_sha256 for event in state.events] == [initial.sha256] * 2


def test_limit_change_requires_exact_signed_human_approval_and_is_hashed():
    key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    public = key.public_key().public_bytes(serialization.Encoding.Raw,
                                           serialization.PublicFormat.Raw)
    old = RiskLimitConfiguration.create({"max_loss": 1000})
    new = RiskLimitConfiguration.create({"max_loss": 800})
    state = start_risk_limit_training(training_id="train-2", initial_limits=old, started_at=T0)
    approval = _signed_change(training_id="train-2", previous_sha=old.sha256,
                              new_sha=new.sha256, epoch=0, private_key=key)
    state = record_risk_limits_for_epoch(state, epoch=0, configuration=new,
        occurred_at=T0 + timedelta(seconds=2), approval=approval,
        trusted_actor_public_keys={"owner-42": public})
    assert state.current == new
    assert state.events[0].approval_sha256 is not None
    assert verify_risk_limit_training_state(state, trusted_actor_public_keys={"owner-42": public})
    with pytest.raises(RiskLimitFreezeError, match="verifiable signed human approval"):
        verify_risk_limit_training_state(state)
    learner_rows = (IQLTransition("s", "A", 1.0, None, True),)
    learner = fit_tabular_iql(
        learner_rows, iterations=2, risk_limit_training_state=state,
        trusted_actor_public_keys={"owner-42": public},
    )
    assert learner.risk_limit_state_sha256 is not None
    with pytest.raises(IQLError, match="risk-limit training state is not valid"):
        fit_tabular_iql(learner_rows, iterations=2, risk_limit_training_state=state)


def test_missing_stale_forged_or_wrong_scope_approval_rejects_change():
    key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    public = key.public_key().public_bytes(serialization.Encoding.Raw,
                                           serialization.PublicFormat.Raw)
    old = RiskLimitConfiguration.create({"max_loss": 1000})
    new = RiskLimitConfiguration.create({"max_loss": 800})
    state = start_risk_limit_training(training_id="train-3", initial_limits=old, started_at=T0)
    with pytest.raises(RiskLimitFreezeError, match="requires"):
        record_risk_limits_for_epoch(state, epoch=0, configuration=new,
                                     occurred_at=T0 + timedelta(seconds=2))
    wrong = _signed_change(training_id="another-run", previous_sha=old.sha256,
                           new_sha=new.sha256, epoch=0, private_key=key)
    with pytest.raises(RiskLimitFreezeError):
        record_risk_limits_for_epoch(state, epoch=0, configuration=new,
            occurred_at=T0 + timedelta(seconds=2), approval=wrong,
            trusted_actor_public_keys={"owner-42": public})
    forged = replace(_signed_change(training_id="train-3", previous_sha=old.sha256,
        new_sha=new.sha256, epoch=0, private_key=key), signature_b64=base64.b64encode(b"x" * 64).decode())
    with pytest.raises(RiskLimitFreezeError, match="signature"):
        record_risk_limits_for_epoch(state, epoch=0, configuration=new,
            occurred_at=T0 + timedelta(seconds=2), approval=forged,
            trusted_actor_public_keys={"owner-42": public})


def test_automated_training_cannot_raise_risk_limits_without_signed_human_approval():
    private_key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    public = private_key.public_key().public_bytes(serialization.Encoding.Raw,
                                                   serialization.PublicFormat.Raw)
    conservative = RiskLimitConfiguration.create({"max_daily_loss_inr": 800,
                                                   "max_gross_inr": 10_000})
    higher_exposure = RiskLimitConfiguration.create({"max_daily_loss_inr": 1_000,
                                                      "max_gross_inr": 15_000})
    state = start_risk_limit_training(training_id="risk-increase", initial_limits=conservative,
                                      started_at=T0)
    with pytest.raises(RiskLimitFreezeError, match="requires separately signed human approval"):
        record_risk_limits_for_epoch(state, epoch=0, configuration=higher_exposure,
                                     occurred_at=T0 + timedelta(seconds=1))

    approval = _signed_change(training_id="risk-increase", previous_sha=conservative.sha256,
                              new_sha=higher_exposure.sha256, epoch=0, private_key=private_key)
    changed = record_risk_limits_for_epoch(
        state, epoch=0, configuration=higher_exposure, occurred_at=T0 + timedelta(seconds=2),
        approval=approval, trusted_actor_public_keys={"owner-42": public})
    assert changed.current == higher_exposure
    assert verify_risk_limit_training_state(
        changed, trusted_actor_public_keys={"owner-42": public})


def test_training_state_verifier_detects_event_tampering_and_bad_epoch_order():
    limits = RiskLimitConfiguration.create({"max_loss": 1000})
    state = start_risk_limit_training(training_id="train-4", initial_limits=limits, started_at=T0)
    state = record_risk_limits_for_epoch(state, epoch=0, configuration=limits,
                                         occurred_at=T0 + timedelta(seconds=1))
    tampered_event = replace(state.events[0], current_limits_sha256="f" * 64)
    with pytest.raises(RiskLimitFreezeError):
        verify_risk_limit_training_state(replace(state, events=(tampered_event,)))
    with pytest.raises(RiskLimitFreezeError, match="contiguous"):
        record_risk_limits_for_epoch(state, epoch=2, configuration=limits,
                                     occurred_at=T0 + timedelta(seconds=2))


def test_append_only_store_restores_signed_limit_chain_for_iql_restart(tmp_path):
    key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    public = key.public_key().public_bytes(serialization.Encoding.Raw,
                                           serialization.PublicFormat.Raw)
    trusted = {"owner-42": public}
    old = RiskLimitConfiguration.create({"max_daily_loss_inr": 1000})
    new = RiskLimitConfiguration.create({"max_daily_loss_inr": 800})
    state = start_risk_limit_training(training_id="durable-training", initial_limits=old,
                                      started_at=T0)
    store = RiskLimitTrainingStateStore(tmp_path / "risk-limits.sqlite", trusted_actor_public_keys=trusted)
    first_hash = store.save(state)
    approval = _signed_change(training_id="durable-training", previous_sha=old.sha256,
                              new_sha=new.sha256, epoch=0, private_key=key)
    changed = record_risk_limits_for_epoch(
        state, epoch=0, configuration=new, occurred_at=T0 + timedelta(seconds=2),
        approval=approval, trusted_actor_public_keys=trusted,
    )
    changed_hash = store.save(changed)
    assert first_hash != changed_hash
    restored = store.load("durable-training")
    assert restored == changed
    learner = fit_tabular_iql((IQLTransition("s", "A", 1.0, None, True),),
                               risk_limit_training_state=restored,
                               trusted_actor_public_keys=trusted, iterations=2)
    assert learner.risk_limit_state_sha256 is not None
    with sqlite3.connect(str(store.path)) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                "UPDATE risk_limit_training_snapshots SET snapshot_json='{}' WHERE training_id=?",
                ("durable-training",),
            )
    store.close()

    untrusted = RiskLimitTrainingStateStore(tmp_path / "risk-limits.sqlite",
                                            trusted_actor_public_keys={"owner-42": b"x" * 32})
    with pytest.raises(RiskLimitFreezeError, match="signature"):
        untrusted.load("durable-training")
    untrusted.close()
