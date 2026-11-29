"""Fail-closed freshness, contract-expiry and session-boundary checks for features."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Literal


class TemporalFeatureError(ValueError):
    """A feature is stale, unavailable, expired, or crosses a forbidden session boundary."""


SessionPolicy = Literal["SAME_SESSION", "COMPLETED_SESSION"]


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise TemporalFeatureError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class TemporalFeatureUse:
    feature_id: str
    observed_at: datetime
    available_at: datetime
    source_session: date
    decision_session: date
    decision_at: datetime
    max_age_seconds: float
    session_policy: SessionPolicy = "SAME_SESSION"
    source_session_close_at: datetime | None = None
    contract_expiry_at: datetime | None = None
    was_forward_filled: bool = False


def validate_temporal_feature(use: TemporalFeatureUse) -> dict[str, object]:
    """Validate one feature use against freshness, availability, expiry and session rules.

    `COMPLETED_SESSION` is intended for explicit previous-close features. It requires
    evidence that the source session had closed by the decision clock; it does not
    permit carrying an incomplete current session or future observation across a day.
    """
    if not isinstance(use, TemporalFeatureUse) or not isinstance(use.feature_id, str) or not use.feature_id.strip():
        raise TemporalFeatureError("a typed temporal feature and feature_id are required")
    decision = _utc(use.decision_at, "decision_at")
    observed = _utc(use.observed_at, "observed_at")
    available = _utc(use.available_at, "available_at")
    if not isinstance(use.source_session, date) or not isinstance(use.decision_session, date):
        raise TemporalFeatureError("source_session and decision_session dates are required")
    if use.session_policy not in {"SAME_SESSION", "COMPLETED_SESSION"}:
        raise TemporalFeatureError("unsupported session policy")
    if (isinstance(use.max_age_seconds, bool) or not isinstance(use.max_age_seconds, (float, int))
            or not math.isfinite(use.max_age_seconds) or use.max_age_seconds < 0):
        raise TemporalFeatureError("max_age_seconds must be finite and non-negative")
    if available < observed:
        raise TemporalFeatureError("feature availability cannot precede observation")
    if observed > decision or available > decision:
        raise TemporalFeatureError("feature observation or availability is after decision time")
    age = (decision - observed).total_seconds()
    if age > use.max_age_seconds:
        raise TemporalFeatureError("feature value is stale at decision time")
    if use.source_session > use.decision_session:
        raise TemporalFeatureError("feature source session is later than decision session")
    if use.session_policy == "SAME_SESSION" and use.source_session != use.decision_session:
        raise TemporalFeatureError("feature violates same-session boundary policy")
    source_close = None
    if use.session_policy == "COMPLETED_SESSION":
        if use.source_session_close_at is None:
            raise TemporalFeatureError("completed-session policy requires source session close evidence")
        source_close = _utc(use.source_session_close_at, "source_session_close_at")
        if source_close.date() != use.source_session:
            raise TemporalFeatureError("source session close timestamp does not match source session")
        if source_close > decision or observed < source_close:
            raise TemporalFeatureError("source session was not completed and available by decision time")

    expiry = None
    if use.contract_expiry_at is not None:
        expiry = _utc(use.contract_expiry_at, "contract_expiry_at")
        if expiry <= decision:
            raise TemporalFeatureError("derivative contract is expired at decision time")
    if use.was_forward_filled and expiry is None:
        raise TemporalFeatureError("forward-filled contract use requires an explicit expiry timestamp")

    return {
        "feature_id": use.feature_id, "status": "VALID", "age_seconds": age,
        "source_session": use.source_session.isoformat(),
        "decision_session": use.decision_session.isoformat(),
        "session_policy": use.session_policy,
        "source_session_close_at": source_close.isoformat() if source_close else None,
        "contract_expiry_at": expiry.isoformat() if expiry else None,
        "was_forward_filled": use.was_forward_filled,
    }


__all__ = ["SessionPolicy", "TemporalFeatureError", "TemporalFeatureUse", "validate_temporal_feature"]
