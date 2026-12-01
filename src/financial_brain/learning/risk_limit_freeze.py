"""Training-time immutable risk-limit snapshots with separately signed changes."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from financial_brain.forward_edge.approvals import (
    Approval,
    ApprovalError,
    approval_scope_sha256,
    approval_signed_payload,
    validate_approval,
    verify_approval_signature,
)


class RiskLimitFreezeError(ValueError):
    """Training risk-limit change is mutable, unapproved, or incorrectly scoped."""


@dataclass(frozen=True, slots=True)
class RiskLimitConfiguration:
    limits: tuple[tuple[str, float], ...]

    @classmethod
    def create(cls, limits: Mapping[str, float]) -> "RiskLimitConfiguration":
        if not isinstance(limits, Mapping) or not limits:
            raise RiskLimitFreezeError("nonempty risk-limit mapping is required")
        items = tuple(sorted(limits.items()))
        if any(not isinstance(name, str) or not name.strip() for name, _ in items):
            raise RiskLimitFreezeError("risk-limit names are required")
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
               for _, value in items):
            raise RiskLimitFreezeError("risk limits must be finite numbers")
        return cls(tuple((name, float(value)) for name, value in items))

    @property
    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(dict(self.limits), sort_keys=True,
                                         separators=(",", ":"), allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class RiskLimitTrainingEvent:
    sequence: int
    occurred_at_utc: str
    previous_limits_sha256: str
    current_limits_sha256: str
    approval_sha256: str | None
    previous_event_sha256: str
    event_sha256: str
    approval: Approval | None = None


@dataclass(frozen=True, slots=True)
class RiskLimitTrainingState:
    training_id: str
    initial_limits_sha256: str
    started_at_utc: datetime
    anchor_sha256: str
    current: RiskLimitConfiguration
    events: tuple[RiskLimitTrainingEvent, ...]
    last_event_sha256: str
    last_event_at_utc: datetime


class RiskLimitTrainingStateStore:
    """Append-only SQLite persistence for verified training risk-limit snapshots."""

    def __init__(self, path: Path, *, trusted_actor_public_keys: Mapping[str, bytes]) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.trusted_actor_public_keys = dict(trusted_actor_public_keys)
        self._connection = sqlite3.connect(str(self.path), isolation_level=None, timeout=30)
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA synchronous=FULL")
        self._connection.execute("""CREATE TABLE IF NOT EXISTS risk_limit_training_snapshots (
            training_id TEXT NOT NULL,
            sequence INTEGER NOT NULL,
            snapshot_json TEXT NOT NULL,
            snapshot_sha256 TEXT NOT NULL,
            previous_snapshot_sha256 TEXT NOT NULL,
            PRIMARY KEY (training_id, sequence),
            UNIQUE (snapshot_sha256)
        )""")
        self._connection.execute("""CREATE TRIGGER IF NOT EXISTS risk_limit_snapshots_no_update
            BEFORE UPDATE ON risk_limit_training_snapshots BEGIN
            SELECT RAISE(ABORT, 'risk-limit training snapshots are immutable'); END""")
        self._connection.execute("""CREATE TRIGGER IF NOT EXISTS risk_limit_snapshots_no_delete
            BEFORE DELETE ON risk_limit_training_snapshots BEGIN
            SELECT RAISE(ABORT, 'risk-limit training snapshots are immutable'); END""")

    def close(self) -> None:
        self._connection.close()

    def save(self, state: RiskLimitTrainingState) -> str:
        verify_risk_limit_training_state(
            state, trusted_actor_public_keys=self.trusted_actor_public_keys,
        )
        payload = _serialize_training_state(state)
        snapshot_json = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                   ensure_ascii=False, allow_nan=False)
        digest = hashlib.sha256(snapshot_json.encode("utf-8")).hexdigest()
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            row = self._connection.execute(
                "SELECT sequence, snapshot_json, snapshot_sha256 "
                "FROM risk_limit_training_snapshots WHERE training_id=? ORDER BY sequence DESC LIMIT 1",
                (state.training_id,),
            ).fetchone()
            previous_digest = "0" * 64
            next_sequence = 0
            if row is not None:
                previous_sequence, previous_json, previous_digest = row
                if previous_json == snapshot_json:
                    self._connection.execute("COMMIT")
                    return str(previous_digest)
                previous_state = _deserialize_training_state(json.loads(previous_json))
                if not _is_state_extension(previous_state, state):
                    raise RiskLimitFreezeError("persisted training state must extend the verified chain head")
                next_sequence = int(previous_sequence) + 1
            self._connection.execute(
                "INSERT INTO risk_limit_training_snapshots VALUES (?, ?, ?, ?, ?)",
                (state.training_id, next_sequence, snapshot_json, digest, previous_digest),
            )
            self._connection.execute("COMMIT")
        except Exception:
            self._connection.execute("ROLLBACK")
            raise
        return digest

    def load(self, training_id: str) -> RiskLimitTrainingState:
        if not isinstance(training_id, str) or not training_id.strip():
            raise RiskLimitFreezeError("training identity is required to restore risk limits")
        rows = self._connection.execute(
            "SELECT sequence, snapshot_json, snapshot_sha256, previous_snapshot_sha256 "
            "FROM risk_limit_training_snapshots WHERE training_id=? ORDER BY sequence",
            (training_id,),
        ).fetchall()
        if not rows:
            raise RiskLimitFreezeError("no persisted risk-limit training state exists")
        previous_digest = "0" * 64
        previous_state: RiskLimitTrainingState | None = None
        restored: RiskLimitTrainingState | None = None
        for expected_sequence, (sequence, snapshot_json, digest, prior_digest) in enumerate(rows):
            calculated = hashlib.sha256(snapshot_json.encode("utf-8")).hexdigest()
            if sequence != expected_sequence or prior_digest != previous_digest or calculated != digest:
                raise RiskLimitFreezeError("persisted risk-limit snapshot chain is invalid")
            current = _deserialize_training_state(json.loads(snapshot_json))
            if current.training_id != training_id:
                raise RiskLimitFreezeError("persisted risk-limit state identity mismatch")
            verify_risk_limit_training_state(
                current, trusted_actor_public_keys=self.trusted_actor_public_keys,
            )
            if previous_state is not None and not _is_state_extension(previous_state, current, allow_equal=True):
                raise RiskLimitFreezeError("persisted risk-limit snapshots do not extend monotonically")
            previous_state, restored, previous_digest = current, current, digest
        assert restored is not None
        return restored


def start_risk_limit_training(*, training_id: str, initial_limits: RiskLimitConfiguration,
                              started_at: datetime) -> RiskLimitTrainingState:
    if not isinstance(training_id, str) or not training_id.strip():
        raise RiskLimitFreezeError("training identity is required")
    if not isinstance(initial_limits, RiskLimitConfiguration):
        raise RiskLimitFreezeError("typed initial risk-limit configuration is required")
    stamp = _utc(started_at)
    anchor = hashlib.sha256(json.dumps({"training_id": training_id,
                                        "initial_limits_sha256": initial_limits.sha256,
                                        "started_at_utc": stamp.isoformat()}, sort_keys=True,
                                       separators=(",", ":")).encode()).hexdigest()
    return RiskLimitTrainingState(training_id, initial_limits.sha256, stamp, anchor,
                                  initial_limits, (), anchor, stamp)


def record_risk_limits_for_epoch(
    state: RiskLimitTrainingState, *, epoch: int, configuration: RiskLimitConfiguration,
    occurred_at: datetime, approval: Approval | None = None,
    trusted_actor_public_keys: Mapping[str, bytes] | None = None,
) -> RiskLimitTrainingState:
    """Append immutable epoch snapshot; changes require exact signed human approval."""
    if not isinstance(state, RiskLimitTrainingState) or not isinstance(configuration, RiskLimitConfiguration):
        raise RiskLimitFreezeError("typed training state and risk configuration are required")
    if type(epoch) is not int or epoch != len(state.events):
        raise RiskLimitFreezeError("risk-limit epoch sequence must be contiguous")
    stamp = _utc(occurred_at)
    if stamp <= state.last_event_at_utc:
        raise RiskLimitFreezeError("risk-limit event timestamps must strictly increase")
    previous_hash, current_hash = state.current.sha256, configuration.sha256
    approval_hash: str | None = None
    if previous_hash != current_hash:
        if approval is None or trusted_actor_public_keys is None:
            raise RiskLimitFreezeError("risk-limit change requires separately signed human approval")
        scope = {"training_id": state.training_id, "previous_limits_sha256": previous_hash,
                 "new_limits_sha256": current_hash, "epoch": epoch}
        scope_hash = approval_scope_sha256(scope)
        try:
            validate_approval(approval, kind="TRAINING_RISK_LIMIT_CHANGE",
                              subject=state.training_id, scope_sha256=scope_hash, now=stamp)
            public_key = trusted_actor_public_keys.get(approval.actor_id)
            if public_key is None:
                raise ApprovalError("approver has no externally trusted public key")
            verify_approval_signature(approval, public_key=public_key)
            if approval.signature_b64 is None:
                raise ApprovalError("approval signature is missing")
        except ApprovalError as exc:
            raise RiskLimitFreezeError(str(exc)) from exc
        approval_hash = hashlib.sha256(approval_signed_payload(approval) + approval.signature_b64.encode()).hexdigest()
    elif approval is not None:
        raise RiskLimitFreezeError("approval is not accepted for an unchanged risk-limit snapshot")

    body = {"schema": "fb.learning.risk_limit_training_event.v1", "training_id": state.training_id,
            "sequence": epoch, "occurred_at_utc": stamp.isoformat(),
            "previous_limits_sha256": previous_hash, "current_limits_sha256": current_hash,
            "approval_sha256": approval_hash, "previous_event_sha256": state.last_event_sha256}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    event = RiskLimitTrainingEvent(epoch, stamp.isoformat(), previous_hash, current_hash,
                                   approval_hash, state.last_event_sha256, digest, approval)
    return RiskLimitTrainingState(state.training_id, state.initial_limits_sha256,
                                  state.started_at_utc, state.anchor_sha256, configuration,
                                  (*state.events, event), digest, stamp)


def verify_risk_limit_training_state(
    state: RiskLimitTrainingState, *,
    trusted_actor_public_keys: Mapping[str, bytes] | None = None,
) -> bool:
    if not isinstance(state, RiskLimitTrainingState):
        raise RiskLimitFreezeError("typed risk-limit training state is required")
    expected_anchor = hashlib.sha256(json.dumps({"training_id": state.training_id,
                                                  "initial_limits_sha256": state.initial_limits_sha256,
                                                  "started_at_utc": state.started_at_utc.isoformat()},
                                                 sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if expected_anchor != state.anchor_sha256:
        raise RiskLimitFreezeError("risk-limit training anchor is invalid")
    previous_event = state.anchor_sha256
    previous_limits = state.initial_limits_sha256
    previous_time = state.started_at_utc
    for expected, event in enumerate(state.events):
        if (event.sequence != expected or len(event.event_sha256) != 64
                or event.previous_limits_sha256 != previous_limits
                or event.previous_event_sha256 != previous_event):
            raise RiskLimitFreezeError("risk-limit event sequence or digest is malformed")
        occurred_at = _utc(datetime.fromisoformat(event.occurred_at_utc))
        if occurred_at <= previous_time:
            raise RiskLimitFreezeError("risk-limit event timestamps are not increasing")
        body = {"schema": "fb.learning.risk_limit_training_event.v1",
                "training_id": state.training_id, "sequence": event.sequence,
                "occurred_at_utc": event.occurred_at_utc,
                "previous_limits_sha256": event.previous_limits_sha256,
                "current_limits_sha256": event.current_limits_sha256,
                "approval_sha256": event.approval_sha256,
                "previous_event_sha256": event.previous_event_sha256}
        calculated = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                             allow_nan=False).encode()).hexdigest()
        if calculated != event.event_sha256:
            raise RiskLimitFreezeError("risk-limit event hash verification failed")
        changed = event.previous_limits_sha256 != event.current_limits_sha256
        if changed:
            approval = event.approval
            if (approval is None or trusted_actor_public_keys is None
                    or event.approval_sha256 is None):
                raise RiskLimitFreezeError("risk-limit change lacks verifiable signed human approval")
            scope = {"training_id": state.training_id,
                     "previous_limits_sha256": event.previous_limits_sha256,
                     "new_limits_sha256": event.current_limits_sha256,
                     "epoch": event.sequence}
            try:
                validate_approval(approval, kind="TRAINING_RISK_LIMIT_CHANGE",
                                  subject=state.training_id,
                                  scope_sha256=approval_scope_sha256(scope), now=occurred_at)
                public_key = trusted_actor_public_keys.get(approval.actor_id)
                if public_key is None:
                    raise ApprovalError("approver has no externally trusted public key")
                verify_approval_signature(approval, public_key=public_key)
                approval_digest = hashlib.sha256(
                    approval_signed_payload(approval) + (approval.signature_b64 or "").encode()
                ).hexdigest()
                if approval_digest != event.approval_sha256:
                    raise ApprovalError("approval digest does not match training event")
            except ApprovalError as exc:
                raise RiskLimitFreezeError(str(exc)) from exc
        elif event.approval is not None or event.approval_sha256 is not None:
            raise RiskLimitFreezeError("unchanged risk-limit epoch must not carry an approval")
        previous_event, previous_limits, previous_time = event.event_sha256, event.current_limits_sha256, occurred_at
    if not state.events:
        if state.current.sha256 != state.initial_limits_sha256 or state.last_event_sha256 != state.anchor_sha256:
            raise RiskLimitFreezeError("unmodified training snapshot differs from its initial anchor")
        if state.last_event_at_utc != state.started_at_utc:
            raise RiskLimitFreezeError("empty training log timestamp differs from its start")
        return True
    if state.events[-1].current_limits_sha256 != state.current.sha256:
        raise RiskLimitFreezeError("current risk-limit snapshot differs from final event")
    if state.events[-1].event_sha256 != state.last_event_sha256:
        raise RiskLimitFreezeError("risk-limit event-chain head mismatch")
    if state.last_event_at_utc != previous_time:
        raise RiskLimitFreezeError("risk-limit event timestamp head mismatch")
    return True


def risk_limit_training_state_sha256(
    state: RiskLimitTrainingState, *,
    trusted_actor_public_keys: Mapping[str, bytes] | None = None,
) -> str:
    """Verify and hash the exact limit state that a training report must retain."""
    verify_risk_limit_training_state(
        state, trusted_actor_public_keys=trusted_actor_public_keys,
    )
    body = {
        "training_id": state.training_id,
        "anchor_sha256": state.anchor_sha256,
        "initial_limits_sha256": state.initial_limits_sha256,
        "current_limits_sha256": state.current.sha256,
        "last_event_sha256": state.last_event_sha256,
        "event_count": len(state.events),
    }
    return hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()).hexdigest()


def _serialize_training_state(state: RiskLimitTrainingState) -> dict[str, object]:
    events: list[dict[str, object]] = []
    for event in state.events:
        approval = event.approval
        approval_body: dict[str, object] | None = None
        if approval is not None:
            approval_body = {
                "kind": approval.kind, "subject": approval.subject,
                "scope_sha256": approval.scope_sha256, "actor_id": approval.actor_id,
                "actor_type": approval.actor_type,
                "approved_at_utc": approval.approved_at_utc.isoformat(),
                "expires_at_utc": approval.expires_at_utc.isoformat(),
                "adr_ref": approval.adr_ref, "signature_b64": approval.signature_b64,
            }
        events.append({
            "sequence": event.sequence, "occurred_at_utc": event.occurred_at_utc,
            "previous_limits_sha256": event.previous_limits_sha256,
            "current_limits_sha256": event.current_limits_sha256,
            "approval_sha256": event.approval_sha256,
            "previous_event_sha256": event.previous_event_sha256,
            "event_sha256": event.event_sha256, "approval": approval_body,
        })
    return {
        "training_id": state.training_id,
        "initial_limits_sha256": state.initial_limits_sha256,
        "started_at_utc": state.started_at_utc.isoformat(),
        "anchor_sha256": state.anchor_sha256,
        "limits": dict(state.current.limits),
        "events": events,
        "last_event_sha256": state.last_event_sha256,
        "last_event_at_utc": state.last_event_at_utc.isoformat(),
    }


def _deserialize_training_state(value: object) -> RiskLimitTrainingState:
    if not isinstance(value, dict):
        raise RiskLimitFreezeError("persisted risk-limit snapshot must be an object")
    try:
        limits = RiskLimitConfiguration.create(value["limits"])
        raw_events = value["events"]
        if not isinstance(raw_events, list):
            raise TypeError("events must be a list")
        events: list[RiskLimitTrainingEvent] = []
        for raw in raw_events:
            if not isinstance(raw, dict):
                raise TypeError("event must be an object")
            approval_raw = raw.get("approval")
            approval = None
            if approval_raw is not None:
                if not isinstance(approval_raw, dict):
                    raise TypeError("approval must be an object")
                approval = Approval(
                    str(approval_raw["kind"]), str(approval_raw["subject"]),
                    str(approval_raw["scope_sha256"]), str(approval_raw["actor_id"]),
                    str(approval_raw["actor_type"]),
                    datetime.fromisoformat(str(approval_raw["approved_at_utc"])),
                    datetime.fromisoformat(str(approval_raw["expires_at_utc"])),
                    None if approval_raw.get("adr_ref") is None else str(approval_raw["adr_ref"]),
                    None if approval_raw.get("signature_b64") is None else str(approval_raw["signature_b64"]),
                )
            events.append(RiskLimitTrainingEvent(
                int(raw["sequence"]), str(raw["occurred_at_utc"]),
                str(raw["previous_limits_sha256"]), str(raw["current_limits_sha256"]),
                None if raw.get("approval_sha256") is None else str(raw["approval_sha256"]),
                str(raw["previous_event_sha256"]), str(raw["event_sha256"]), approval,
            ))
        return RiskLimitTrainingState(
            str(value["training_id"]), str(value["initial_limits_sha256"]),
            datetime.fromisoformat(str(value["started_at_utc"])), str(value["anchor_sha256"]),
            limits, tuple(events), str(value["last_event_sha256"]),
            datetime.fromisoformat(str(value["last_event_at_utc"])),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RiskLimitFreezeError("persisted risk-limit snapshot is malformed") from exc


def _is_state_extension(
    previous: RiskLimitTrainingState, current: RiskLimitTrainingState, *, allow_equal: bool = False,
) -> bool:
    if (previous.training_id != current.training_id
            or previous.initial_limits_sha256 != current.initial_limits_sha256
            or previous.anchor_sha256 != current.anchor_sha256
            or previous.started_at_utc != current.started_at_utc
            or len(current.events) < len(previous.events)):
        return False
    if not allow_equal and len(current.events) <= len(previous.events):
        return False
    return all(left.event_sha256 == right.event_sha256
               for left, right in zip(previous.events, current.events, strict=False))


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise RiskLimitFreezeError("event timestamp must be timezone aware")
    return value.astimezone(timezone.utc)


__all__ = ["RiskLimitConfiguration", "RiskLimitFreezeError", "RiskLimitTrainingEvent",
           "RiskLimitTrainingState", "RiskLimitTrainingStateStore", "record_risk_limits_for_epoch",
           "risk_limit_training_state_sha256", "start_risk_limit_training",
           "verify_risk_limit_training_state"]
