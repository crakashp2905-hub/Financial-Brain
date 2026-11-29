"""Causal event-availability flags for Indian exchange and issuer disclosures.

The feature builder accepts normalized, source-hashed rows. Publication/known-at
timestamps are explicit, revisions remain separate records, and nothing not yet
available at the decision clock contributes to counts or lineage.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal


EventKind = Literal["NSE_FILING", "BSE_ANNOUNCEMENT", "RESULTS", "SHAREHOLDING", "FINANCIAL_REVISION"]
EVENT_KINDS: tuple[EventKind, ...] = (
    "NSE_FILING", "BSE_ANNOUNCEMENT", "RESULTS", "SHAREHOLDING", "FINANCIAL_REVISION")


class EventAvailabilityError(ValueError):
    """Invalid source event or decision-time input."""


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise EventAvailabilityError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class SourceEvent:
    event_id: str
    issuer_id: str
    kind: EventKind
    published_at: datetime
    available_at: datetime
    source_id: str
    source_sha256: str
    revision_of: str | None = None

    def __post_init__(self) -> None:
        if not all(isinstance(value, str) and value.strip() for value in
                   (self.event_id, self.issuer_id, self.kind, self.source_id)):
            raise EventAvailabilityError("event, issuer, kind, and source identities are required")
        if self.kind not in EVENT_KINDS:
            raise EventAvailabilityError("unsupported source event kind")
        digest = self.source_sha256
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise EventAvailabilityError("source_sha256 must be lowercase SHA-256")
        published = _utc(self.published_at, "published_at")
        available = _utc(self.available_at, "available_at")
        if available < published:
            raise EventAvailabilityError("event cannot be available before publication/known-at time")
        if self.revision_of is not None and (not self.revision_of.strip() or self.revision_of == self.event_id):
            raise EventAvailabilityError("revision_of must identify a different prior event")


def build_event_availability(events: Iterable[SourceEvent], *, decision_at: datetime,
                             windows_days: tuple[int, ...] = (5, 20, 60)) -> dict[str, object]:
    """Count known source events by type and lookback window at a decision timestamp.

    Rows use their source publication/known-at clock as `published_at`, and an
    independently captured availability clock as `available_at`. When the feed
    has no trustworthy clock, the caller must omit the event rather than substitute
    business date or current ingestion time without recording that limitation.
    """
    cutoff = _utc(decision_at, "decision_at")
    if (not windows_days or any(type(window) is not int or window <= 0 for window in windows_days)
            or len(set(windows_days)) != len(windows_days)):
        raise EventAvailabilityError("windows_days must be distinct positive integers")
    rows = list(events)
    if any(not isinstance(row, SourceEvent) for row in rows):
        raise EventAvailabilityError("events must be SourceEvent records")
    if len({row.event_id for row in rows}) != len(rows):
        raise EventAvailabilityError("source event IDs must be unique")
    known_by_kind: dict[str, list[SourceEvent]] = defaultdict(list)
    for row in rows:
        published, available = _utc(row.published_at, "published_at"), _utc(row.available_at, "available_at")
        if published <= cutoff and available <= cutoff:
            known_by_kind[row.kind].append(row)

    result: dict[str, object] = {
        "schema": "fb.event-availability.v1", "decision_at": cutoff.isoformat(),
        "windows_days": list(windows_days), "sources": {},
    }
    sources: dict[str, dict[str, object]] = {}
    for kind in EVENT_KINDS:
        known = known_by_kind.get(kind, [])
        windows: dict[str, dict[str, int | bool]] = {}
        for days in windows_days:
            lower = cutoff - timedelta(days=days)
            matched = [row for row in known if lower < _utc(row.published_at, "published_at") <= cutoff]
            windows[f"{days}d"] = {
                "count": len(matched), "present": bool(matched),
                "revision_count": sum(row.revision_of is not None for row in matched),
            }
        latest = max((_utc(row.published_at, "published_at") for row in known), default=None)
        sources[kind] = {
            "known_count": len(known),
            "latest_age_seconds": (cutoff - latest).total_seconds() if latest is not None else None,
            "windows": windows,
            "lineage": sorted({(row.source_id, row.source_sha256) for row in known}),
        }
    result["sources"] = sources
    return result
