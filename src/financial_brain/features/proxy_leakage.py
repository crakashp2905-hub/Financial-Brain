"""Point-in-time audits for common proxy and revised-data leakage mechanisms."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
LeakageMechanism = Literal["CONSTITUENT_VINTAGE", "PUBLISHED_EVENT", "CORPORATE_ACTION"]
AdjustmentBasis = Literal["RAW", "SPLIT_ADJUSTED", "TOTAL_RETURN"]


class ProxyLeakageError(ValueError):
    """Leakage audit input is malformed or unsupported."""


def _utc(value: datetime | None, field: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ProxyLeakageError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class ProxyLeakageUse:
    use_id: str
    feature_id: str
    mechanism: LeakageMechanism
    decision_at: datetime
    source_available_at: datetime | None = None
    feature_timestamp: datetime | None = None
    publication_at: datetime | None = None
    source_vintage_at: datetime | None = None
    uses_revised_constituents: bool = False
    adjustment_basis: AdjustmentBasis | None = None
    action_effective_at: datetime | None = None
    action_available_at: datetime | None = None
    uses_future_adjustment_factor: bool = False
    source_id: str | None = None
    source_sha256: str | None = None
    action_source_id: str | None = None
    action_source_sha256: str | None = None

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip()
               for value in (self.use_id, self.feature_id)):
            raise ProxyLeakageError("use_id and feature_id are required")
        if self.mechanism not in {"CONSTITUENT_VINTAGE", "PUBLISHED_EVENT", "CORPORATE_ACTION"}:
            raise ProxyLeakageError("unsupported leakage mechanism")
        if self.adjustment_basis not in {None, "RAW", "SPLIT_ADJUSTED", "TOTAL_RETURN"}:
            raise ProxyLeakageError("unsupported adjustment basis")
        for name in ("uses_revised_constituents", "uses_future_adjustment_factor"):
            if type(getattr(self, name)) is not bool:
                raise ProxyLeakageError(f"{name} must be boolean")
        for name in ("source_id", "action_source_id"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ProxyLeakageError(f"{name} must be a nonempty identifier when supplied")
        for name in ("source_sha256", "action_source_sha256"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not _SHA256.fullmatch(value)):
                raise ProxyLeakageError(f"{name} must be lowercase SHA-256 when supplied")
        for name in ("decision_at", "source_available_at", "feature_timestamp", "publication_at",
                     "source_vintage_at", "action_effective_at", "action_available_at"):
            value = _utc(getattr(self, name), name)
            if value is not None:
                object.__setattr__(self, name, value)


def audit_proxy_leakage(use: ProxyLeakageUse) -> dict[str, Any]:
    """Return CLEAR, LEAKAGE or INDETERMINATE with explicit point-in-time findings.

    `INDETERMINATE` is not treated as a pass. Missing source-vintage/action evidence must
    be resolved before a research feature can be declared leakage-free.
    """
    if not isinstance(use, ProxyLeakageUse):
        raise ProxyLeakageError("a typed ProxyLeakageUse record is required")
    decision = use.decision_at
    leak: list[str] = []
    unknown: list[str] = []
    if use.source_available_at is None:
        unknown.append("MISSING_SOURCE_AVAILABILITY_CLOCK")
    elif use.source_available_at > decision:
        leak.append("SOURCE_UNAVAILABLE_AT_DECISION")
    if use.feature_timestamp is not None and use.feature_timestamp > decision:
        leak.append("FEATURE_TIMESTAMP_AFTER_DECISION")
    if use.source_id is None or use.source_sha256 is None:
        unknown.append("MISSING_SOURCE_ID_OR_HASH")

    if use.mechanism == "CONSTITUENT_VINTAGE":
        if use.uses_revised_constituents:
            leak.append("REVISED_CONSTITUENT_MEMBERSHIP_USED")
        if use.source_vintage_at is None:
            unknown.append("MISSING_CONSTITUENT_VINTAGE_CLOCK")
        elif use.source_vintage_at > decision:
            leak.append("CONSTITUENT_VINTAGE_AFTER_DECISION")

    elif use.mechanism == "PUBLISHED_EVENT":
        if use.publication_at is None:
            unknown.append("MISSING_EVENT_PUBLICATION_CLOCK")
        else:
            if use.publication_at > decision:
                leak.append("EVENT_NOT_PUBLISHED_AT_DECISION")
            if use.feature_timestamp is not None and use.feature_timestamp < use.publication_at:
                leak.append("EVENT_FEATURE_BACKDATED_BEFORE_PUBLICATION")
            if (use.source_available_at is not None
                    and use.source_available_at < use.publication_at):
                leak.append("SOURCE_AVAILABLE_BEFORE_EVENT_PUBLICATION")

    else:
        if use.adjustment_basis is None:
            unknown.append("MISSING_ADJUSTMENT_BASIS")
        elif use.adjustment_basis != "RAW":
            if use.uses_future_adjustment_factor:
                leak.append("FUTURE_CORPORATE_ACTION_FACTOR_USED")
            if use.action_effective_at is None:
                unknown.append("MISSING_ACTION_EFFECTIVE_CLOCK")
            if use.action_available_at is None:
                unknown.append("MISSING_ACTION_AVAILABILITY_CLOCK")
            elif use.action_available_at > decision:
                leak.append("CORPORATE_ACTION_UNAVAILABLE_AT_DECISION")
            if use.action_source_id is None or use.action_source_sha256 is None:
                unknown.append("MISSING_CORPORATE_ACTION_SOURCE_EVIDENCE")

    status = "LEAKAGE" if leak else "INDETERMINATE" if unknown else "CLEAR"
    return {
        "schema": "fb.proxy-leakage-audit.v1", "use_id": use.use_id,
        "feature_id": use.feature_id, "mechanism": use.mechanism,
        "status": status, "leakage_findings": sorted(set(leak)),
        "evidence_gaps": sorted(set(unknown)),
        "decision_at": decision.isoformat(),
    }


__all__ = ["AdjustmentBasis", "LeakageMechanism", "ProxyLeakageError", "ProxyLeakageUse",
           "audit_proxy_leakage"]
