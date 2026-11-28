"""Shared rules separating executable paper fills from valuation-only evidence."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any


class ExecutionEvidenceError(ValueError):
    """An event presents a valuation estimate as an executable fill."""


def require_fresh_quote(*, observed_at: datetime, available_at: datetime,
                        execution_at: datetime, max_age: timedelta) -> None:
    """Require source and receipt clocks to be ordered and within the frozen age bound."""
    clocks = (observed_at, available_at, execution_at)
    if any(value.tzinfo is None or value.utcoffset() is None for value in clocks):
        raise ExecutionEvidenceError("quote and execution clocks must be timezone-aware")
    if max_age <= timedelta(0):
        raise ExecutionEvidenceError("maximum quote age must be positive")
    observed = observed_at.astimezone(timezone.utc)
    available = available_at.astimezone(timezone.utc)
    execution = execution_at.astimezone(timezone.utc)
    if observed > available or available > execution:
        raise ExecutionEvidenceError("quote must be observed and available before execution")
    if execution - observed > max_age or execution - available > max_age:
        raise ExecutionEvidenceError("stale quote cannot support an execution fill")


_NON_EXECUTABLE_LABELS = frozenset({
    "MARK_ONLY",
    "STALE_LAST_GOOD",
    "STALE_QUOTE",
    "VALUATION_ONLY",
    "VALUATION_ESTIMATE",
})
_VALUATION_FLAGS = frozenset({"valuation_only", "valuation_estimate_only", "stale_last_good"})


def is_execution_fill(event: Mapping[str, Any]) -> bool:
    """Return whether an event is explicitly a fill and not marked valuation-only.

    This deliberately does not certify fill authenticity or quality. Provider receipts,
    paper simulation provenance, and strategy eligibility remain separate controls.
    """
    if event.get("event_kind") != "FILL":
        return False
    metadata = event.get("metadata")
    if not isinstance(metadata, Mapping):
        return True
    if any(metadata.get(flag) is True for flag in _VALUATION_FLAGS):
        return False
    evidence = metadata.get("execution_evidence")
    return not (isinstance(evidence, str) and evidence.strip().upper() in _NON_EXECUTABLE_LABELS)


def require_executable_fill(event_kind: str, evidence_class: str,
                            metadata: Mapping[str, object]) -> None:
    """Reject explicit stale/valuation-only markers on canonical fill events."""
    if event_kind != "FILL":
        return
    candidate = {"event_kind": event_kind, "evidence_class": evidence_class, "metadata": metadata}
    if not is_execution_fill(candidate) or evidence_class.strip().upper() in _NON_EXECUTABLE_LABELS:
        raise ExecutionEvidenceError("valuation-only or stale evidence cannot be recorded as an execution fill")


__all__ = ["ExecutionEvidenceError", "is_execution_fill", "require_executable_fill", "require_fresh_quote"]
