"""Fail-closed data-rights and instrument-capability admission for paper strategies.

This validates declared evidence and permissions at a point in time. It does not
independently authenticate provider contracts or prove that cited capabilities are true.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from financial_brain.forward_edge.data_permissions import DataPermission, DataUse
from financial_brain.paper.capabilities import PaperCapability


class CapabilityStatus(StrEnum):
    VERIFIED = "VERIFIED"
    UNKNOWN = "UNKNOWN"
    DENIED = "DENIED"


@dataclass(frozen=True)
class DataRequirement:
    capability: str
    source_id: str
    use: DataUse

    def __post_init__(self) -> None:
        if not self.capability.strip() or not self.source_id.strip():
            raise ValueError("data requirement needs capability and source IDs")
        if not isinstance(self.use, DataUse):
            raise ValueError("data requirement use must be a DataUse value")


@dataclass(frozen=True)
class InstrumentCapabilityEvidence:
    instrument_id: str
    capability: str
    source_id: str
    source_sha256: str
    evidence_ref: str
    status: CapabilityStatus
    effective_from: date | None
    effective_through: date | None = None
    reviewer: str | None = None

    def __post_init__(self) -> None:
        if not all(value.strip() for value in
                   (self.instrument_id, self.capability, self.source_id, self.evidence_ref)):
            raise ValueError("capability evidence identity and source are required")
        if not isinstance(self.status, CapabilityStatus):
            raise ValueError("capability evidence status must be a CapabilityStatus value")
        if re.fullmatch(r"[0-9a-f]{64}", self.source_sha256) is None:
            raise ValueError("capability evidence source hash must be lowercase SHA-256")
        if self.status is CapabilityStatus.VERIFIED and (
                self.effective_from is None or not self.reviewer or not self.reviewer.strip()):
            raise ValueError("verified capability needs an effective date and reviewer")
        if self.status is not CapabilityStatus.VERIFIED and (
                self.effective_from is not None or self.effective_through is not None):
            raise ValueError("unknown or denied capability cannot assert an effective period")
        if (self.effective_through is not None and
                (self.effective_from is None or self.effective_through < self.effective_from)):
            raise ValueError("capability evidence end date precedes its start date")

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "InstrumentCapabilityEvidence":
        expected = {"instrument_id", "capability", "source_id", "source_sha256", "evidence_ref",
                    "status", "effective_from", "effective_through", "reviewer"}
        if not isinstance(value, dict) or set(value) != expected:
            raise ValueError("instrument capability evidence has missing or unknown fields")
        try:
            text_values = {field_name: value[field_name] for field_name in
                           ("instrument_id", "capability", "source_id", "source_sha256", "evidence_ref")}
            for field_name, field_value in text_values.items():
                if not isinstance(field_value, str):
                    raise ValueError(f"{field_name} must be a string")
            start = value["effective_from"]
            through = value["effective_through"]
            status = value["status"]
            if not isinstance(status, str):
                raise ValueError("capability status must be a string")
            if start is not None and not isinstance(start, str):
                raise ValueError("effective_from must be a date string or null")
            if through is not None and not isinstance(through, str):
                raise ValueError("effective_through must be a date string or null")
            reviewer = value["reviewer"]
            if reviewer is not None and not isinstance(reviewer, str):
                raise ValueError("reviewer must be a string or null")
            instrument_id = text_values["instrument_id"]
            capability = text_values["capability"]
            source_id = text_values["source_id"]
            source_sha256 = text_values["source_sha256"]
            evidence_ref = text_values["evidence_ref"]
            assert isinstance(instrument_id, str) and isinstance(capability, str)
            assert isinstance(source_id, str) and isinstance(source_sha256, str)
            assert isinstance(evidence_ref, str)
            return cls(
                instrument_id=instrument_id, capability=capability, source_id=source_id,
                source_sha256=source_sha256, evidence_ref=evidence_ref, status=CapabilityStatus(status),
                effective_from=date.fromisoformat(start) if isinstance(start, str) else None,
                effective_through=date.fromisoformat(through) if isinstance(through, str) else None,
                reviewer=reviewer,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(str(exc)) from exc

    def as_dict(self) -> dict[str, str | None]:
        return {
            "instrument_id": self.instrument_id, "capability": self.capability,
            "source_id": self.source_id, "source_sha256": self.source_sha256,
            "evidence_ref": self.evidence_ref, "status": self.status.value,
            "effective_from": self.effective_from.isoformat() if self.effective_from else None,
            "effective_through": self.effective_through.isoformat() if self.effective_through else None,
            "reviewer": self.reviewer,
        }


@dataclass(frozen=True)
class AdmissionResult:
    decision: str
    strategy_id: str
    reasons: tuple[str, ...]
    evidence_sha256: str

    @property
    def admitted(self) -> bool:
        return self.decision == "ADMITTED"


def evaluate_paper_admission(*, strategy: PaperCapability,
                             requirements: tuple[DataRequirement, ...],
                             instrument_ids: tuple[str, ...], on: date,
                             permissions: tuple[DataPermission, ...],
                             capabilities: tuple[InstrumentCapabilityEvidence, ...]
                             ) -> AdmissionResult:
    """Admit only if every declared input is permitted and every instrument supports it.

    Requirements must cover exactly the strategy inventory's declared data needs. This
    prevents a caller from silently omitting a required data class. Unknown, expired,
    denied, duplicate, or missing evidence blocks admission.
    """
    if not strategy.paper_only:
        raise ValueError("paper admission cannot authorize a non-paper capability")
    if not instrument_ids or any(not value.strip() for value in instrument_ids):
        raise ValueError("instrument IDs must be non-empty")
    if len(set(instrument_ids)) != len(instrument_ids):
        raise ValueError("instrument IDs must be unique")
    expected = set(strategy.requires)
    supplied = {requirement.capability for requirement in requirements}
    reasons: set[str] = set()
    if supplied != expected:
        missing = sorted(expected - supplied)
        extra = sorted(supplied - expected)
        if missing:
            reasons.add("REQUIREMENT_MISSING:" + ",".join(missing))
        if extra:
            reasons.add("REQUIREMENT_UNDECLARED:" + ",".join(extra))
    if len(supplied) != len(requirements):
        reasons.add("REQUIREMENT_DUPLICATE")

    for requirement in requirements:
        matches = [permission for permission in permissions
                   if permission.source_id == requirement.source_id
                   and permission.use is requirement.use]
        if len(matches) != 1:
            reasons.add(f"PERMISSION_MISSING_OR_AMBIGUOUS:{requirement.source_id}:{requirement.use}")
        elif not matches[0].allows(source_id=requirement.source_id,
                                   use=requirement.use, on=on):
            reasons.add(f"PERMISSION_NOT_ALLOWED:{requirement.source_id}:{requirement.use}")
        for instrument_id in instrument_ids:
            evidence = [row for row in capabilities
                        if row.instrument_id == instrument_id
                        and row.capability == requirement.capability
                        and row.source_id == requirement.source_id]
            if len(evidence) != 1:
                reasons.add(f"CAPABILITY_MISSING_OR_AMBIGUOUS:{instrument_id}:{requirement.capability}")
                continue
            row = evidence[0]
            if (row.status is not CapabilityStatus.VERIFIED or row.effective_from is None
                    or row.effective_from > on
                    or (row.effective_through is not None and on > row.effective_through)):
                reasons.add(f"CAPABILITY_NOT_VERIFIED_OR_EXPIRED:{instrument_id}:{requirement.capability}")

    evidence_body = {
        "strategy": {"name": strategy.name, "mode": strategy.mode, "adapter": strategy.adapter,
                     "version": strategy.version, "requires": sorted(strategy.requires)},
        "requirements": sorted((row.capability, row.source_id, row.use.value)
                               for row in requirements),
        "instruments": sorted(instrument_ids), "on": on.isoformat(),
        "permissions": sorted((row.source_id, row.use.value, row.status.value,
                                row.effective_from.isoformat() if row.effective_from else None,
                                row.effective_through.isoformat() if row.effective_through else None,
                                row.evidence_ref, row.reviewer) for row in permissions),
        "capabilities": sorted((row.instrument_id, row.capability, row.source_id,
                                 row.source_sha256, row.evidence_ref, row.status.value,
                                 row.effective_from.isoformat() if row.effective_from else None,
                                 row.effective_through.isoformat() if row.effective_through else None,
                                 row.reviewer) for row in capabilities),
    }
    canonical = json.dumps(evidence_body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return AdmissionResult("BLOCKED" if reasons else "ADMITTED", strategy.name,
                           tuple(sorted(reasons)), hashlib.sha256(canonical.encode()).hexdigest())
