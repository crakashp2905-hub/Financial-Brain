"""Frozen, read-only context records for fixture-only research campaigns.

The catalog carries summaries and content digests rather than opening files or
datasets itself. Callers must create it from sources they are permitted to use.
External summaries are screened before a campaign can expose them to a model.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from ..security.untrusted import require_safe

CONTEXT_CATEGORIES = frozenset({
    "DATASET_CATALOG",
    "FAILED_TRIAL",
    "SOURCE_CODE",
    "ECONOMIC_RESEARCH",
    "RESEARCH_NOTE",
})
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SOURCE_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,511}$")
MAX_SUMMARY_CHARS = 12_000
MAX_TITLE_CHARS = 512
MAX_CATALOG_BYTES = 400_000


class ResearchContextError(ValueError):
    """Invalid, unsafe, or unavailable research context."""


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def _utc_timestamp(value: str) -> str:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ResearchContextError("availability timestamp must be explicit UTC ending in Z")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ResearchContextError("availability timestamp must be ISO-8601 UTC") from exc
    if parsed.utcoffset() != timedelta(0):
        raise ResearchContextError("availability timestamp must use UTC")
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class ResearchContextRecord:
    """A small, immutable pointer and screened summary for a permitted source."""

    record_id: str
    category: str
    title: str
    summary: str
    source_ref: str
    content_sha256: str
    available_at_utc: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.record_id, str) or not _IDENTIFIER.fullmatch(self.record_id):
            raise ResearchContextError("record_id must be a stable identifier")
        if not isinstance(self.category, str) or self.category not in CONTEXT_CATEGORIES:
            raise ResearchContextError("unsupported research context category")
        for field_name in ("title", "summary"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ResearchContextError(f"{field_name} is required")
        if len(self.title) > MAX_TITLE_CHARS:
            raise ResearchContextError("context title exceeds the size limit")
        if len(self.summary) > MAX_SUMMARY_CHARS:
            raise ResearchContextError("context summary exceeds the size limit")
        for field_name in ("title", "summary"):
            try:
                require_safe(getattr(self, field_name),
                             source=f"research context {self.record_id} {field_name}")
            except ValueError as exc:
                raise ResearchContextError(str(exc)) from exc
        if (not isinstance(self.source_ref, str) or not _SOURCE_REF.fullmatch(self.source_ref)
                or "\\" in self.source_ref
                or any(part == ".." for part in self.source_ref.split("/"))):
            raise ResearchContextError("source_ref must be a safe relative reference")
        if not isinstance(self.content_sha256, str) or not _SHA256.fullmatch(self.content_sha256):
            raise ResearchContextError("content_sha256 must be lowercase SHA-256 hex")
        if self.category == "DATASET_CATALOG" and self.available_at_utc is None:
            raise ResearchContextError("dataset catalog records require point-in-time availability")
        if self.available_at_utc is not None:
            object.__setattr__(self, "available_at_utc", _utc_timestamp(self.available_at_utc))


@dataclass(frozen=True)
class ResearchContextCatalog:
    """Immutable source snapshot grouped by explicit research-context category."""

    records: tuple[ResearchContextRecord, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.records, tuple):
            raise ResearchContextError("catalog records must be an immutable tuple")
        if any(not isinstance(record, ResearchContextRecord) for record in self.records):
            raise ResearchContextError("catalog contains an invalid record")
        ids = [record.record_id for record in self.records]
        if len(ids) != len(set(ids)):
            raise ResearchContextError("catalog record IDs must be unique")
        ordered = tuple(sorted(
            self.records, key=lambda record: (record.category, record.record_id)
        ))
        if len(_canonical([asdict(record) for record in ordered]).encode("utf-8")) > MAX_CATALOG_BYTES:
            raise ResearchContextError("catalog exceeds the aggregate size limit")
        object.__setattr__(self, "records", ordered)

    @property
    def snapshot_sha256(self) -> str:
        body = [asdict(record) for record in self.records]
        return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()

    def read(self, category: str) -> tuple[ResearchContextRecord, ...]:
        """Return only immutable records from one declared category."""
        if category not in CONTEXT_CATEGORIES:
            raise ResearchContextError("context category is not allowlisted")
        return tuple(record for record in self.records if record.category == category)

    def coverage(self) -> dict[str, int]:
        """Return a deterministic count for every declared context category."""
        return {category: sum(record.category == category for record in self.records)
                for category in sorted(CONTEXT_CATEGORIES)}


__all__ = [
    "CONTEXT_CATEGORIES", "ResearchContextCatalog", "ResearchContextError",
    "ResearchContextRecord",
]
