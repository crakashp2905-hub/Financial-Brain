"""Deterministic as-of batches for out-of-order, duplicate, and corrected feature inputs."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class FeatureEventBatchError(ValueError):
    """Feature input events cannot form a deterministic, point-in-time batch."""


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise FeatureEventBatchError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _canonical_sha(value: Any) -> str:
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise FeatureEventBatchError("feature event payload must be finite canonical JSON") from exc
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class FeatureInputEvent:
    stream_id: str
    event_id: str
    instrument_id: str
    event_at: datetime
    available_at: datetime
    source_id: str
    source_sha256: str
    payload: dict[str, Any]
    sequence: int = 0
    supersedes_event_id: str | None = None

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip() for value in (
                self.stream_id, self.event_id, self.instrument_id, self.source_id)):
            raise FeatureEventBatchError("stream, event, instrument and source IDs are required")
        event_at, available = _utc(self.event_at, "event_at"), _utc(self.available_at, "available_at")
        object.__setattr__(self, "event_at", event_at)
        object.__setattr__(self, "available_at", available)
        if available < event_at:
            raise FeatureEventBatchError("event cannot be available before its event timestamp")
        if not isinstance(self.source_sha256, str) or not _SHA256.fullmatch(self.source_sha256):
            raise FeatureEventBatchError("source_sha256 must be lowercase SHA-256")
        if type(self.sequence) is not int or self.sequence < 0:
            raise FeatureEventBatchError("sequence must be a non-negative integer")
        if self.supersedes_event_id is not None and (
                not isinstance(self.supersedes_event_id, str) or not self.supersedes_event_id.strip()
                or self.supersedes_event_id == self.event_id):
            raise FeatureEventBatchError("supersedes_event_id must identify a different event")
        if not isinstance(self.payload, dict):
            raise FeatureEventBatchError("payload must be an object")
        _canonical_sha(self.payload)

    @property
    def content_sha256(self) -> str:
        return _canonical_sha(self.as_dict())

    def as_dict(self) -> dict[str, Any]:
        return {
            "stream_id": self.stream_id, "event_id": self.event_id,
            "instrument_id": self.instrument_id, "event_at": self.event_at.isoformat(),
            "available_at": self.available_at.isoformat(), "source_id": self.source_id,
            "source_sha256": self.source_sha256, "payload": self.payload,
            "sequence": self.sequence, "supersedes_event_id": self.supersedes_event_id,
        }


@dataclass(frozen=True, slots=True)
class FeatureEventBatch:
    stream_id: str
    as_of: datetime
    events: tuple[FeatureInputEvent, ...]
    visible_history: tuple[FeatureInputEvent, ...]
    duplicate_deliveries: int
    superseded_event_ids: tuple[str, ...]
    batch_sha256: str

    @classmethod
    def build(cls, *, stream_id: str, events: tuple[FeatureInputEvent, ...] | list[FeatureInputEvent],
              as_of: datetime) -> "FeatureEventBatch":
        if not isinstance(stream_id, str) or not stream_id.strip():
            raise FeatureEventBatchError("stream_id is required")
        cutoff = _utc(as_of, "as_of")
        if any(not isinstance(event, FeatureInputEvent) for event in events):
            raise FeatureEventBatchError("all inputs must be FeatureInputEvent records")
        if any(event.stream_id != stream_id for event in events):
            raise FeatureEventBatchError("batch contains an event from another stream")

        unique: dict[str, FeatureInputEvent] = {}
        visible_deliveries = 0
        for event in events:
            if event.available_at > cutoff:
                continue
            visible_deliveries += 1
            prior = unique.get(event.event_id)
            if prior is not None and prior.content_sha256 != event.content_sha256:
                raise FeatureEventBatchError("event identity was reused with different content")
            unique[event.event_id] = event

        visible = tuple(sorted(unique.values(), key=lambda event: (
            event.event_at, event.sequence, event.event_id)))
        by_id = {event.event_id: event for event in visible}
        superseded_by: dict[str, str] = {}
        for correction in visible:
            previous_id = correction.supersedes_event_id
            if previous_id is None:
                continue
            previous = by_id.get(previous_id)
            if previous is None:
                raise FeatureEventBatchError("correction parent is absent from the as-of event history")
            if previous.instrument_id != correction.instrument_id:
                raise FeatureEventBatchError("correction cannot supersede another instrument's event")
            if correction.available_at <= previous.available_at:
                raise FeatureEventBatchError("correction must become available strictly after its parent")
            if previous_id in superseded_by:
                raise FeatureEventBatchError("conflicting corrections supersede the same event")
            superseded_by[previous_id] = correction.event_id

        superseded = tuple(sorted(superseded_by))
        active = tuple(event for event in visible if event.event_id not in superseded_by)
        body = {
            "schema": "fb.feature-event-batch.v1", "stream_id": stream_id,
            "as_of": cutoff.isoformat(), "active_events": [event.as_dict() for event in active],
            "visible_event_ids": [event.event_id for event in visible],
            "superseded_event_ids": superseded,
        }
        digest = _canonical_sha(body)
        return cls(stream_id, cutoff, active, visible,
                   visible_deliveries - len(unique), superseded, digest)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": "fb.feature-event-batch.v1", "stream_id": self.stream_id,
            "as_of": self.as_of.isoformat(), "events": [event.as_dict() for event in self.events],
            "visible_history": [event.as_dict() for event in self.visible_history],
            "duplicate_deliveries": self.duplicate_deliveries,
            "superseded_event_ids": list(self.superseded_event_ids),
            "batch_sha256": self.batch_sha256,
        }


__all__ = ["FeatureEventBatch", "FeatureEventBatchError", "FeatureInputEvent"]
