"""Evidence-bound research outcome vocabulary; outcomes never grant promotion authority."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum

from .contracts import EvidenceRef


class ResearchOutcomeError(ValueError):
    """An outcome status is unsupported or its evidence is insufficient for that claim."""


class ResearchOutcomeStatus(StrEnum):
    FAIL = "FAIL"
    NO_EDGE = "NO_EDGE"
    CANDIDATE = "CANDIDATE"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    PAPER_CONFIRMED = "PAPER_CONFIRMED"


class OutcomeEvidenceTier(StrEnum):
    FIXTURE = "FIXTURE"
    REPLAY = "REPLAY"
    LOCAL_PAPER = "LOCAL_PAPER"
    ATTESTED_FORWARD = "ATTESTED_FORWARD"


@dataclass(frozen=True, slots=True)
class ResearchOutcome:
    """A typed result whose claim strength is bounded by linked evidence provenance."""

    hypothesis_id: str
    status: ResearchOutcomeStatus
    evaluated_at_utc: datetime
    evidence_tier: OutcomeEvidenceTier
    evidence_refs: tuple[EvidenceRef, ...]
    reason_codes: tuple[str, ...]
    missing_evidence: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.hypothesis_id, str) or not self.hypothesis_id.strip():
            raise ResearchOutcomeError("hypothesis_id is required")
        if not isinstance(self.status, ResearchOutcomeStatus):
            raise ResearchOutcomeError("status must use ResearchOutcomeStatus")
        if not isinstance(self.evidence_tier, OutcomeEvidenceTier):
            raise ResearchOutcomeError("evidence_tier must use OutcomeEvidenceTier")
        if (not isinstance(self.evaluated_at_utc, datetime) or self.evaluated_at_utc.tzinfo is None
                or self.evaluated_at_utc.utcoffset() is None):
            raise ResearchOutcomeError("evaluated_at_utc must be timezone-aware")
        evaluated_at = self.evaluated_at_utc.astimezone(timezone.utc)
        object.__setattr__(self, "evaluated_at_utc", evaluated_at)
        if not isinstance(self.evidence_refs, tuple) or any(
                not isinstance(item, EvidenceRef) for item in self.evidence_refs):
            raise ResearchOutcomeError("evidence_refs must contain typed EvidenceRef records")
        if len({item.evidence_id for item in self.evidence_refs}) != len(self.evidence_refs):
            raise ResearchOutcomeError("evidence references must be unique")
        if any(item.available_at_utc > evaluated_at for item in self.evidence_refs):
            raise ResearchOutcomeError("outcome cannot cite evidence unavailable at evaluation time")
        for name in ("reason_codes", "missing_evidence"):
            values = getattr(self, name)
            if (not isinstance(values, tuple)
                    or any(not isinstance(value, str) or not value.strip() for value in values)
                    or len(set(values)) != len(values)):
                raise ResearchOutcomeError(f"{name} must be unique nonempty strings")
        if not self.reason_codes:
            raise ResearchOutcomeError("every outcome requires an explicit reason code")
        if self.status is ResearchOutcomeStatus.INSUFFICIENT_EVIDENCE:
            if not self.missing_evidence:
                raise ResearchOutcomeError("INSUFFICIENT_EVIDENCE must list the missing evidence")
        elif self.missing_evidence:
            raise ResearchOutcomeError("missing_evidence is only valid for INSUFFICIENT_EVIDENCE")
        elif not self.evidence_refs:
            raise ResearchOutcomeError("evidence-backed outcomes require at least one evidence reference")
        if self.status is ResearchOutcomeStatus.CANDIDATE and self.evidence_tier is OutcomeEvidenceTier.FIXTURE:
            raise ResearchOutcomeError("fixture evidence cannot establish a research candidate")
        if self.status is ResearchOutcomeStatus.PAPER_CONFIRMED and self.evidence_tier not in {
            OutcomeEvidenceTier.LOCAL_PAPER, OutcomeEvidenceTier.ATTESTED_FORWARD,
        }:
            raise ResearchOutcomeError("PAPER_CONFIRMED requires prospective paper or attested-forward evidence")

    def machine_record(self) -> dict[str, object]:
        """Serialize provenance and explicit limitations; never imply release permission."""
        body: dict[str, object] = {
            "schema": "fb.research-outcome.v1",
            "hypothesis_id": self.hypothesis_id,
            "status": self.status.value,
            "evaluated_at_utc": self.evaluated_at_utc.isoformat(),
            "evidence_tier": self.evidence_tier.value,
            "evidence_refs": [
                {"evidence_id": ref.evidence_id, "sha256": ref.sha256,
                 "available_at_utc": ref.available_at_utc.isoformat(), "source_id": ref.source_id}
                for ref in self.evidence_refs
            ],
            "reason_codes": list(self.reason_codes),
            "missing_evidence": list(self.missing_evidence),
            "promotion_authority": False,
        }
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                               allow_nan=False)
        body["record_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return body


__all__ = ["OutcomeEvidenceTier", "ResearchOutcome", "ResearchOutcomeError", "ResearchOutcomeStatus"]
