"""Training-time immutable risk-limit snapshots with separately signed changes."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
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


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise RiskLimitFreezeError("event timestamp must be timezone aware")
    return value.astimezone(timezone.utc)


__all__ = ["RiskLimitConfiguration", "RiskLimitFreezeError", "RiskLimitTrainingEvent",
           "RiskLimitTrainingState", "record_risk_limits_for_epoch",
           "start_risk_limit_training", "verify_risk_limit_training_state"]
