"""Rights-aware, evidence-only literature comparison packets for research ideas.

This module consumes curated citation metadata and hashes; it does not fetch,
copy, rank, or redistribute public literature and cannot qualify a trading edge.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from enum import StrEnum
from urllib.parse import urlsplit

_SHA = re.compile(r"^[0-9a-f]{64}$")
_MAX_SOURCES = 10
_MAX_CITATIONS = 100


class LiteratureComparisonError(ValueError):
    """Invalid citation, rights, or evidence-only comparison input."""


class RightsStatus(StrEnum):
    OPEN_ACCESS = "OPEN_ACCESS"
    LICENSED_RESEARCH_USE = "LICENSED_RESEARCH_USE"
    LINK_ONLY = "LINK_ONLY"
    UNKNOWN = "UNKNOWN"


class ClaimRelation(StrEnum):
    SUPPORTS = "SUPPORTS"
    CONTRADICTS = "CONTRADICTS"
    QUALIFIES = "QUALIFIES"
    METHOD_CONTEXT = "METHOD_CONTEXT"


def _required(value: str, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise LiteratureComparisonError(f"{field} is required")


def _sha(value: str, field: str) -> None:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise LiteratureComparisonError(f"{field} must be lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class PublicSource:
    source_id: str
    title: str
    canonical_url: str
    publisher: str
    publication_date: date
    captured_at_utc: datetime
    content_sha256: str
    rights_status: RightsStatus
    license_url: str | None
    attribution_required: bool
    storage_permitted: bool

    def __post_init__(self) -> None:
        for name in ("source_id", "title", "publisher"):
            _required(getattr(self, name), name)
        parsed_url = urlsplit(self.canonical_url) if isinstance(self.canonical_url, str) else None
        if (parsed_url is None or parsed_url.scheme != "https" or not parsed_url.hostname
                or parsed_url.username is not None or parsed_url.password is not None):
            raise LiteratureComparisonError("canonical_url must use HTTPS")
        if not isinstance(self.publication_date, date) or isinstance(self.publication_date, datetime):
            raise LiteratureComparisonError("publication_date must be a date")
        if (not isinstance(self.captured_at_utc, datetime) or self.captured_at_utc.tzinfo is None
                or self.captured_at_utc.utcoffset() is None):
            raise LiteratureComparisonError("captured_at_utc must be timezone-aware")
        if self.captured_at_utc.utcoffset() != timezone.utc.utcoffset(self.captured_at_utc):
            raise LiteratureComparisonError("captured_at_utc must be UTC")
        if self.publication_date > self.captured_at_utc.date():
            raise LiteratureComparisonError("source publication cannot follow capture time")
        _sha(self.content_sha256, "content_sha256")
        if not isinstance(self.rights_status, RightsStatus):
            raise LiteratureComparisonError("rights_status must be declared")
        if not isinstance(self.attribution_required, bool) or not isinstance(self.storage_permitted, bool):
            raise LiteratureComparisonError("attribution and storage permissions must be explicit booleans")
        if self.rights_status in {RightsStatus.OPEN_ACCESS, RightsStatus.LICENSED_RESEARCH_USE}:
            _required(self.license_url or "", "license_url")
            license = urlsplit(self.license_url or "")
            if license.scheme != "https" or not license.hostname or license.username is not None or license.password is not None:
                raise LiteratureComparisonError("license_url must use HTTPS")
            if not self.storage_permitted:
                raise LiteratureComparisonError("declared research-use rights must permit storing derived citation metadata")
        elif self.storage_permitted:
            raise LiteratureComparisonError("unknown or link-only rights cannot permit content storage")


@dataclass(frozen=True, slots=True)
class LiteratureCitation:
    source_id: str
    locator: str
    excerpt_sha256: str
    related_hypothesis_id: str
    relation: ClaimRelation
    rationale: str

    def __post_init__(self) -> None:
        for name in ("source_id", "locator", "related_hypothesis_id", "rationale"):
            _required(getattr(self, name), name)
        _sha(self.excerpt_sha256, "excerpt_sha256")
        if not isinstance(self.relation, ClaimRelation):
            raise LiteratureComparisonError("relation must be a declared evidence relation")


def build_literature_comparison(*, hypothesis_id: str, hypothesis_sha256: str,
                                sources: tuple[PublicSource, ...],
                                citations: tuple[LiteratureCitation, ...]) -> dict[str, object]:
    """Build a bounded, source-rights-aware comparison with no alpha scoring."""
    _required(hypothesis_id, "hypothesis_id")
    _sha(hypothesis_sha256, "hypothesis_sha256")
    if not isinstance(sources, tuple) or any(not isinstance(row, PublicSource) for row in sources):
        raise LiteratureComparisonError("sources must be a typed tuple")
    if not isinstance(citations, tuple) or any(not isinstance(row, LiteratureCitation) for row in citations):
        raise LiteratureComparisonError("citations must be a typed tuple")
    if len(sources) > _MAX_SOURCES or len(citations) > _MAX_CITATIONS:
        raise LiteratureComparisonError("source or citation bound exceeded")
    if not sources or not citations:
        raise LiteratureComparisonError("at least one source and one citation are required")
    source_ids = [row.source_id for row in sources]
    if len(source_ids) != len(set(source_ids)):
        raise LiteratureComparisonError("source_id values must be unique")
    known_sources = set(source_ids)
    for row in citations:
        if row.source_id not in known_sources:
            raise LiteratureComparisonError("citation refers to an unregistered source")
        if row.related_hypothesis_id != hypothesis_id:
            raise LiteratureComparisonError("citation is bound to a different hypothesis")
    rows = [{"source_id": source.source_id, "title": source.title,
             "canonical_url": source.canonical_url, "publisher": source.publisher,
             "publication_date": source.publication_date.isoformat(),
             "captured_at_utc": source.captured_at_utc.isoformat(),
             "content_sha256": source.content_sha256,
             "rights_status": source.rights_status.value,
             "license_url": source.license_url,
             "attribution_required": source.attribution_required,
             "storage_permitted": source.storage_permitted} for source in sources]
    citation_rows = [{"source_id": cite.source_id, "locator": cite.locator,
                      "excerpt_sha256": cite.excerpt_sha256,
                      "related_hypothesis_id": cite.related_hypothesis_id,
                      "relation": cite.relation.value, "rationale": cite.rationale}
                     for cite in citations]
    relation_counts = {relation.value: sum(cite.relation is relation for cite in citations)
                       for relation in ClaimRelation}
    body: dict[str, object] = {
        "schema": "fb.agent-literature-comparison.v1", "hypothesis_id": hypothesis_id,
        "hypothesis_sha256": hypothesis_sha256, "evidence_tier": "LITERATURE_CONTEXT_ONLY",
        "sources": rows, "citations": citation_rows, "relation_counts": relation_counts,
        "source_count": len(sources), "citation_count": len(citations),
        "conclusions": {"popularity_used_as_evidence": False,
                        "text_similarity_used_as_evidence": False,
                        "empirical_alpha_evidence_added": False,
                        "causal_claim_established": False,
                        "trading_authorized": False},
        "limitations": ["Inputs are caller curated; this module does not retrieve or authenticate sources.",
                        "Content is represented by hashes and citations; full text is not copied or redistributed.",
                        "Rights declarations are not independently verified."]}
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    return body
