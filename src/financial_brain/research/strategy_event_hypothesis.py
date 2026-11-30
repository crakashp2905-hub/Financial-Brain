"""Point-in-time event hypotheses anchored to published/available clocks, never fiscal labels."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from enum import StrEnum

from financial_brain.research.strategy_grammar import PredictedDirection


class EventHypothesisError(ValueError):
    """Event hypothesis, publication clock, or revision lineage is invalid."""


class EventAnchor(StrEnum):
    PUBLICATION = "PUBLICATION"


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise EventHypothesisError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _sha(value: str, name: str) -> None:
    if not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise EventHypothesisError(f"{name} must be lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class PublicationEventHypothesis:
    hypothesis_id: str
    event_kind: str
    anchor: EventAnchor
    predicted_direction: PredictedDirection
    forecast_horizon_bars: int
    mechanism: str
    null_statement: str
    falsifying_test: str

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip() for value in (
            self.hypothesis_id, self.event_kind, self.mechanism, self.null_statement, self.falsifying_test,
        )):
            raise EventHypothesisError("event hypothesis requires identity, kind, mechanism, null and falsifier")
        if self.anchor is not EventAnchor.PUBLICATION:
            raise EventHypothesisError("event hypotheses must use the publication timestamp anchor")
        if not isinstance(self.predicted_direction, PredictedDirection):
            raise EventHypothesisError("event hypothesis direction must be typed")
        if type(self.forecast_horizon_bars) is not int or self.forecast_horizon_bars <= 0:
            raise EventHypothesisError("event forecast horizon must be a positive integer")


@dataclass(frozen=True, slots=True)
class PublishedEvent:
    event_id: str
    logical_event_id: str
    issuer_id: str
    event_kind: str
    published_at: datetime
    available_at: datetime
    publication_clock_source: str
    source_sha256: str
    value_sha256: str
    revision_of: str | None = None
    fiscal_period_end: date | None = None

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip() for value in (
            self.event_id, self.logical_event_id, self.issuer_id, self.event_kind,
            self.publication_clock_source,
        )):
            raise EventHypothesisError("event identity and independently sourced publication clock are required")
        published = _utc(self.published_at, "published_at")
        available = _utc(self.available_at, "available_at")
        if available < published:
            raise EventHypothesisError("event availability cannot precede its publication timestamp")
        _sha(self.source_sha256, "source hash")
        _sha(self.value_sha256, "event value hash")
        if self.revision_of is not None and (
            not isinstance(self.revision_of, str) or not self.revision_of.strip() or self.revision_of == self.event_id
        ):
            raise EventHypothesisError("revision must identify a different prior event ID")
        if self.fiscal_period_end is not None and type(self.fiscal_period_end) is not date:
            raise EventHypothesisError("fiscal period end is metadata, not an event clock")


@dataclass(frozen=True, slots=True)
class EventSnapshot:
    event_id: str
    logical_event_id: str
    issuer_id: str
    event_kind: str
    published_at: datetime
    available_at: datetime
    publication_clock_source: str
    source_sha256: str
    value_sha256: str
    visible_revision_chain: tuple[str, ...]
    publication_age_seconds: float
    fiscal_period_end: date | None


def select_events_as_of(
    hypothesis: PublicationEventHypothesis,
    events: tuple[PublishedEvent, ...],
    *,
    decision_at: datetime,
) -> tuple[EventSnapshot, ...]:
    """Select the latest visible version per logical event, filtering solely on publish/available clocks."""
    if not isinstance(hypothesis, PublicationEventHypothesis):
        raise EventHypothesisError("event selection requires a typed publication-time hypothesis")
    cutoff = _utc(decision_at, "decision_at")
    if not isinstance(events, tuple) or any(not isinstance(row, PublishedEvent) for row in events):
        raise EventHypothesisError("events must be an immutable tuple of typed publication records")
    if len({row.event_id for row in events}) != len(events):
        raise EventHypothesisError("event IDs must be unique")
    by_id = {row.event_id: row for row in events}
    by_logical: dict[str, list[PublishedEvent]] = {}
    for row in events:
        if row.event_kind != hypothesis.event_kind:
            continue
        if row.revision_of is not None:
            parent = by_id.get(row.revision_of)
            if parent is None or parent.logical_event_id != row.logical_event_id or (
                parent.issuer_id, parent.event_kind
            ) != (row.issuer_id, row.event_kind):
                raise EventHypothesisError("revision parent must exist within the same logical event/issuer/kind")
            if parent.published_at > row.published_at or parent.available_at > row.available_at:
                raise EventHypothesisError("revision publication/availability clocks cannot precede its parent")
        by_logical.setdefault(row.logical_event_id, []).append(row)

    snapshots = []
    for logical_id, versions in sorted(by_logical.items()):
        visible = {row.event_id: row for row in versions
                   if _utc(row.published_at, "published_at") <= cutoff
                   and _utc(row.available_at, "available_at") <= cutoff}
        if not visible:
            continue
        roots = [row for row in versions if row.revision_of is None]
        if len(roots) != 1:
            raise EventHypothesisError("each logical event must have exactly one original publication")
        current = roots[0]
        if current.event_id not in visible:
            continue
        chain = [current.event_id]
        while True:
            children = [row for row in versions if row.revision_of == current.event_id and row.event_id in visible]
            if len(children) > 1:
                raise EventHypothesisError("event revision lineage branches; resolve corrections before hypothesis use")
            if not children:
                break
            current = children[0]
            chain.append(current.event_id)
        snapshots.append(EventSnapshot(
            current.event_id, logical_id, current.issuer_id, current.event_kind,
            _utc(current.published_at, "published_at"), _utc(current.available_at, "available_at"),
            current.publication_clock_source, current.source_sha256, current.value_sha256,
            tuple(chain), (cutoff - _utc(current.published_at, "published_at")).total_seconds(),
            current.fiscal_period_end,
        ))
    return tuple(snapshots)


def event_snapshot_sha256(snapshot: EventSnapshot) -> str:
    if not isinstance(snapshot, EventSnapshot):
        raise EventHypothesisError("snapshot hash requires a typed event snapshot")
    body = {
        "event_id": snapshot.event_id,
        "logical_event_id": snapshot.logical_event_id,
        "issuer_id": snapshot.issuer_id,
        "event_kind": snapshot.event_kind,
        "published_at": snapshot.published_at.isoformat(),
        "available_at": snapshot.available_at.isoformat(),
        "publication_clock_source": snapshot.publication_clock_source,
        "source_sha256": snapshot.source_sha256,
        "value_sha256": snapshot.value_sha256,
        "visible_revision_chain": snapshot.visible_revision_chain,
        "publication_age_seconds": snapshot.publication_age_seconds,
    }
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


__all__ = [
    "EventAnchor", "EventHypothesisError", "EventSnapshot", "PublicationEventHypothesis",
    "PublishedEvent", "event_snapshot_sha256", "select_events_as_of",
]
