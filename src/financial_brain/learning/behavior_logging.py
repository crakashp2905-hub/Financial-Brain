"""Receipts binding logged behavior-policy probabilities to a decision event."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Mapping


class BehaviorLoggingError(ValueError):
    """Behavior propensity lacks valid decision-time provenance."""


def probability_distribution_sha256(probabilities: Mapping[str, float]) -> str:
    if not probabilities or any(not isinstance(action, str) or not action.strip()
                                for action in probabilities):
        raise BehaviorLoggingError("named behavior action probabilities are required")
    payload = json.dumps(dict(sorted(probabilities.items())), sort_keys=True,
                         separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class BehaviorPolicyLoggingReceipt:
    decision_id: str
    behavior_policy_id: str
    behavior_policy_version: str
    decision_at: datetime
    logged_at: datetime
    probabilities_sha256: str
    source_event_sha256: str

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip() for value in (
            self.decision_id, self.behavior_policy_id, self.behavior_policy_version,
        )):
            raise BehaviorLoggingError("decision and behavior-policy identities are required")
        for field in ("decision_at", "logged_at"):
            value = getattr(self, field)
            if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
                raise BehaviorLoggingError(f"{field} must be timezone-aware")
            object.__setattr__(self, field, value.astimezone(timezone.utc))
        if self.logged_at > self.decision_at:
            raise BehaviorLoggingError("behavior probabilities must be logged no later than decision time")
        for value, name in ((self.probabilities_sha256, "probabilities"),
                            (self.source_event_sha256, "source event")):
            if (not isinstance(value, str) or len(value) != 64
                    or any(ch not in "0123456789abcdef" for ch in value)):
                raise BehaviorLoggingError(f"{name} receipt must be lowercase SHA-256")

    def validates(self, *, decision_id: str, probabilities: Mapping[str, float],
                  decision_at: datetime | None = None, source_event_sha256: str | None = None) -> bool:
        if decision_id != self.decision_id:
            return False
        if probability_distribution_sha256(probabilities) != self.probabilities_sha256:
            return False
        if decision_at is not None and decision_at.astimezone(timezone.utc) != self.decision_at:
            return False
        return source_event_sha256 is None or source_event_sha256 == self.source_event_sha256


__all__ = ["BehaviorLoggingError", "BehaviorPolicyLoggingReceipt", "probability_distribution_sha256"]
