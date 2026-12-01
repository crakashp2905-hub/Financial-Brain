"""Bind a human's signed paper-only approval to an exact recommendation and rationale."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import re
from typing import Any

from .approvals import (
    ApprovalError,
    ApprovalReceiptStore,
    approval_scope_sha256,
    approval_signed_payload,
)
from .decision_journal import DecisionJournal, DecisionJournalError, DecisionRecord


class PaperRecommendationApprovalError(ValueError):
    """A paper recommendation lacks a current, exact-scope human approval."""


_SHA = re.compile(r"^[0-9a-f]{64}$")
_POLICY: dict[str, dict[str, frozenset[str]]] = {
    "SWING": {"BUY": frozenset({"SHARES"}), "SELL": frozenset({"SHARES"}),
              "HOLD": frozenset(), "NO_TRADE": frozenset()},
    "INTRADAY": {"BUY": frozenset({"SHARES"}), "SELL": frozenset({"SHARES"}),
                 "HOLD": frozenset(), "NO_TRADE": frozenset()},
    "OPTIONS": {"BUY_CALL": frozenset({"LOTS"}), "BUY_PUT": frozenset({"LOTS"}),
                "SELL_CALL": frozenset({"LOTS"}), "SELL_PUT": frozenset({"LOTS"}),
                "HOLD": frozenset(), "NO_TRADE": frozenset()},
    "ETF": {"ADD": frozenset({"SHARES", "INR"}), "REDUCE": frozenset({"SHARES", "INR"}),
            "HOLD": frozenset(), "NO_TRADE": frozenset()},
    "MUTUAL_FUND": {"ADD": frozenset({"UNITS", "INR"}),
                    "REDUCE": frozenset({"UNITS", "INR"}),
                    "REDEEM": frozenset({"UNITS", "INR"}),
                    "SWITCH": frozenset({"UNITS", "INR"}),
                    "HOLD": frozenset(), "NO_TRADE": frozenset()},
    "FUTURES": {"BUY": frozenset({"CONTRACTS"}), "SELL": frozenset({"CONTRACTS"}),
                "HOLD": frozenset(), "NO_TRADE": frozenset()},
}


@dataclass(frozen=True, slots=True)
class PaperRecommendation:
    session_id: str
    decision_id: str
    desk: str
    action: str
    instrument_id: str
    proposed_size: str | None
    size_unit: str | None
    rationale: str
    reason_codes: tuple[str, ...]
    input_sha256: str
    evidence_sha256: tuple[str, ...]
    proposed_at: datetime

    def __post_init__(self) -> None:
        for field_name in ("session_id", "decision_id", "desk", "action", "instrument_id", "rationale"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise PaperRecommendationApprovalError(f"{field_name} is required")
        if self.desk not in _POLICY or self.action not in _POLICY[self.desk]:
            raise PaperRecommendationApprovalError("action is not supported for the selected desk")
        allowed_units = _POLICY[self.desk][self.action]
        if not allowed_units:
            if self.proposed_size is not None or self.size_unit is not None:
                raise PaperRecommendationApprovalError("HOLD/NO_TRADE cannot carry a proposed size")
        else:
            if self.size_unit not in allowed_units or not isinstance(self.proposed_size, str):
                raise PaperRecommendationApprovalError("action requires an allowed positive decimal size")
            try:
                size = Decimal(self.proposed_size)
            except InvalidOperation as exc:
                raise PaperRecommendationApprovalError("proposed_size must be a decimal string") from exc
            if not size.is_finite() or size <= 0:
                raise PaperRecommendationApprovalError("proposed_size must be finite and positive")
        for name, value in (("input_sha256", self.input_sha256),):
            if not isinstance(value, str) or not _SHA.fullmatch(value):
                raise PaperRecommendationApprovalError(f"{name} must be lowercase SHA-256")
        if not isinstance(self.evidence_sha256, tuple) or not self.evidence_sha256:
            raise PaperRecommendationApprovalError("at least one hash-bound evidence item is required")
        if (any(not isinstance(value, str) or not _SHA.fullmatch(value)
                for value in self.evidence_sha256)
                or len(set(self.evidence_sha256)) != len(self.evidence_sha256)):
            raise PaperRecommendationApprovalError("evidence hashes must be unique lowercase SHA-256 values")
        if not isinstance(self.reason_codes, tuple) or not self.reason_codes or any(
                not isinstance(code, str) or not code.strip() for code in self.reason_codes):
            raise PaperRecommendationApprovalError("one or more nonempty reason codes are required")
        if len(set(self.reason_codes)) != len(self.reason_codes):
            raise PaperRecommendationApprovalError("reason codes must be unique")
        if (not isinstance(self.proposed_at, datetime) or self.proposed_at.tzinfo is None
                or self.proposed_at.utcoffset() is None):
            raise PaperRecommendationApprovalError("proposed_at must be timezone-aware")

    def body(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "decision_id": self.decision_id,
            "desk": self.desk,
            "action": self.action,
            "instrument_id": self.instrument_id,
            "proposed_size": self.proposed_size,
            "size_unit": self.size_unit,
            "rationale": self.rationale,
            "reason_codes": sorted(self.reason_codes),
            "input_sha256": self.input_sha256,
            "evidence_sha256": sorted(self.evidence_sha256),
            "proposed_at_utc": self.proposed_at.astimezone(timezone.utc).isoformat(),
        }


def recommendation_approval_scope_sha256(
    recommendation: PaperRecommendation, *, human_decision_reason: str,
) -> str:
    """Hash the recommendation and the human's reason for approving its paper use."""
    if not isinstance(recommendation, PaperRecommendation):
        raise PaperRecommendationApprovalError("typed paper recommendation is required")
    if not isinstance(human_decision_reason, str) or not human_decision_reason.strip():
        raise PaperRecommendationApprovalError("human_decision_reason is required")
    try:
        return approval_scope_sha256({
            "schema": "fb.paper-recommendation-approval-scope.v1",
            "decision": "APPROVE_PAPER_ONLY",
            "recommendation": recommendation.body(),
            "human_decision_reason": human_decision_reason.strip(),
            "orders_created": False,
            "real_redemption_authorized": False,
        })
    except ApprovalError as exc:
        raise PaperRecommendationApprovalError(str(exc)) from exc


def record_approved_paper_recommendation(
    *,
    recommendation: PaperRecommendation,
    human_decision_reason: str,
    approvals: ApprovalReceiptStore,
    journal: DecisionJournal,
    now: datetime,
) -> dict[str, Any]:
    """Verify exact human approval, then append a paper-only reasoning receipt.

    For MF ``REDEEM`` or ``SWITCH`` the receipt records a recommendation only; it
    never creates an order, reserves units, moves cash, or authorizes a real action.
    """
    if not isinstance(approvals, ApprovalReceiptStore) or not isinstance(journal, DecisionJournal):
        raise PaperRecommendationApprovalError("durable approval and decision journals are required")
    if now.tzinfo is None or now.utcoffset() is None:
        raise PaperRecommendationApprovalError("now must be timezone-aware")
    now_utc = now.astimezone(timezone.utc)
    proposed_at = recommendation.proposed_at.astimezone(timezone.utc)
    if now_utc < proposed_at:
        raise PaperRecommendationApprovalError("approval decision precedes the recommendation")
    scope = recommendation_approval_scope_sha256(
        recommendation, human_decision_reason=human_decision_reason,
    )
    try:
        approval = approvals.find(
            kind="PAPER_RECOMMENDATION", subject=recommendation.decision_id,
            scope_sha256=scope, now=now_utc,
        )
    except ApprovalError as exc:
        raise PaperRecommendationApprovalError(f"approval journal verification failed: {exc}") from exc
    if approval is None:
        raise PaperRecommendationApprovalError(
            "current signed human approval for this exact recommendation and rationale is required"
        )
    if approval.approved_at_utc.astimezone(timezone.utc) < proposed_at:
        raise PaperRecommendationApprovalError("human approval predates the recommendation")
    assert approval.signature_b64 is not None
    signed_receipt_hash = hashlib.sha256(
        approval_signed_payload(approval) + approval.signature_b64.encode("ascii")
    ).hexdigest()
    payload = {
        "schema": "fb.paper-approved-recommendation.v1",
        "recommendation": recommendation.body(),
        "human_decision": "APPROVE_PAPER_ONLY",
        "human_decision_reason": human_decision_reason.strip(),
        "human_actor_id": approval.actor_id,
        "human_actor_type": approval.actor_type,
        "approval_approved_at_utc": approval.approved_at_utc.astimezone(timezone.utc).isoformat(),
        "approval_expires_at_utc": approval.expires_at_utc.astimezone(timezone.utc).isoformat(),
        "approval_scope_sha256": scope,
        "signed_approval_content_sha256": signed_receipt_hash,
        "paper_only": True,
        "orders_created": False,
        "real_redemption_authorized": False,
    }
    record = DecisionRecord(
        session_id=recommendation.session_id,
        strategy_id=f"{recommendation.desk}:{recommendation.instrument_id}",
        decision_id=recommendation.decision_id,
        outcome="PAPER_APPROVED",
        decided_at=now_utc,
        reason_codes=(*recommendation.reason_codes, "HUMAN_APPROVED_PAPER_ONLY"),
        input_sha256=recommendation.input_sha256,
        payload=payload,
    )
    try:
        appended = journal.append(record)
    except DecisionJournalError as exc:
        raise PaperRecommendationApprovalError(f"decision journal rejected receipt: {exc}") from exc
    return {
        "decision_id": recommendation.decision_id,
        "decision_record_sha256": record.sha256(),
        "approval_scope_sha256": scope,
        "human_actor_id": approval.actor_id,
        "status": "RECORDED" if appended else "ALREADY_RECORDED",
        "paper_only": True,
        "orders_created": False,
        "real_redemption_authorized": False,
    }


__all__ = [
    "PaperRecommendation", "PaperRecommendationApprovalError",
    "recommendation_approval_scope_sha256", "record_approved_paper_recommendation",
]
