from dataclasses import replace
from datetime import datetime, timedelta, timezone
import base64

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from financial_brain.forward_edge.approvals import (
    Approval, ApprovalReceiptStore, approval_signed_payload,
)
from financial_brain.forward_edge.decision_journal import DecisionJournal
from financial_brain.forward_edge.paper_recommendation_approval import (
    PaperRecommendation,
    PaperRecommendationApprovalError,
    recommendation_approval_scope_sha256,
    record_approved_paper_recommendation,
)


UTC = timezone.utc
NOW = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)


def _recommendation(**changes):
    values = {
        "session_id": "2026-12-01",
        "decision_id": "paper-decision-1",
        "desk": "MUTUAL_FUND",
        "action": "REDEEM",
        "instrument_id": "scheme-123",
        "proposed_size": "5.25",
        "size_unit": "UNITS",
        "rationale": "Exit-load and opportunity-cost review favors a paper redemption proposal.",
        "reason_codes": ("COST_HURDLE_CLEARED", "HUMAN_REVIEW_REQUIRED"),
        "input_sha256": "a" * 64,
        "evidence_sha256": ("b" * 64, "c" * 64),
        "proposed_at": NOW - timedelta(minutes=2),
    }
    return PaperRecommendation(**(values | changes))


def _signed_approval(recommendation, private_key, *, reason="Reviewed evidence; approve paper proposal.",
                     approved_at=None):
    scope = recommendation_approval_scope_sha256(
        recommendation, human_decision_reason=reason,
    )
    unsigned = Approval(
        "PAPER_RECOMMENDATION", recommendation.decision_id, scope,
        "owner-17", "human", approved_at or NOW - timedelta(minutes=1), NOW + timedelta(hours=1),
    )
    return replace(unsigned, signature_b64=base64.b64encode(
        private_key.sign(approval_signed_payload(unsigned)),
    ).decode("ascii")), reason


def _stores(tmp_path, recommendation, *, reason="Reviewed evidence; approve paper proposal."):
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )
    approval, reason = _signed_approval(recommendation, private, reason=reason)
    approvals = ApprovalReceiptStore(
        tmp_path / "approvals.sqlite3", trusted_actor_keys={"owner-17": public},
    )
    approvals.append(approval, now=NOW)
    journal = DecisionJournal(tmp_path / "decisions.sqlite3")
    return approvals, journal, reason


def test_signed_human_approval_is_bound_to_rationale_and_recorded_paper_only(tmp_path):
    recommendation = _recommendation()
    approvals, journal, reason = _stores(tmp_path, recommendation)
    try:
        result = record_approved_paper_recommendation(
            recommendation=recommendation, human_decision_reason=reason,
            approvals=approvals, journal=journal, now=NOW,
        )
        assert result["status"] == "RECORDED"
        assert result["human_actor_id"] == "owner-17"
        assert result["paper_only"] is True
        assert result["orders_created"] is False
        assert result["real_redemption_authorized"] is False
        record = journal.session_records("2026-12-01")[0]
        assert record["outcome"] == "PAPER_APPROVED"
        assert record["payload"]["recommendation"]["action"] == "REDEEM"
        assert record["payload"]["human_decision_reason"] == reason
        assert record["payload"]["real_redemption_authorized"] is False
        replay = record_approved_paper_recommendation(
            recommendation=recommendation, human_decision_reason=reason,
            approvals=approvals, journal=journal, now=NOW,
        )
        assert replay["status"] == "ALREADY_RECORDED"
    finally:
        journal.close()
        approvals.close()


def test_approval_does_not_transfer_to_changed_reason_action_or_size(tmp_path):
    recommendation = _recommendation()
    approvals, journal, reason = _stores(tmp_path, recommendation)
    try:
        with pytest.raises(PaperRecommendationApprovalError, match="exact recommendation"):
            record_approved_paper_recommendation(
                recommendation=recommendation, human_decision_reason="Different human reason.",
                approvals=approvals, journal=journal, now=NOW,
            )
        changed = replace(recommendation, proposed_size="50")
        with pytest.raises(PaperRecommendationApprovalError, match="exact recommendation"):
            record_approved_paper_recommendation(
                recommendation=changed, human_decision_reason=reason,
                approvals=approvals, journal=journal, now=NOW,
            )
        assert journal.session_records("2026-12-01") == []
    finally:
        journal.close()
        approvals.close()


def test_no_approval_expiry_and_proposal_clock_fail_closed(tmp_path):
    recommendation = _recommendation()
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )
    approvals = ApprovalReceiptStore(
        tmp_path / "approvals.sqlite3", trusted_actor_keys={"owner-17": public},
    )
    journal = DecisionJournal(tmp_path / "decisions.sqlite3")
    try:
        with pytest.raises(PaperRecommendationApprovalError, match="signed human approval"):
            record_approved_paper_recommendation(
                recommendation=recommendation,
                human_decision_reason="Reviewed evidence.", approvals=approvals,
                journal=journal, now=NOW,
            )
        reason = "Reviewed evidence; approve paper proposal."
        old_approval, _ = _signed_approval(
            recommendation, private, reason=reason, approved_at=NOW - timedelta(minutes=3),
        )
        approvals.append(old_approval, now=NOW)
        with pytest.raises(PaperRecommendationApprovalError, match="predates"):
            record_approved_paper_recommendation(
                recommendation=recommendation, human_decision_reason=reason,
                approvals=approvals, journal=journal, now=NOW,
            )
        with pytest.raises(PaperRecommendationApprovalError, match="precedes"):
            record_approved_paper_recommendation(
                recommendation=recommendation,
                human_decision_reason="Reviewed evidence.", approvals=approvals,
                journal=journal, now=NOW - timedelta(minutes=3),
            )
    finally:
        journal.close()
        approvals.close()


@pytest.mark.parametrize("changes", [
    {"desk": "MUTUAL_FUND", "action": "REDEEM", "proposed_size": "0", "size_unit": "UNITS"},
    {"desk": "OPTIONS", "action": "BUY_CALL", "proposed_size": "1.5", "size_unit": "SHARES"},
    {"desk": "ETF", "action": "HOLD", "proposed_size": "1", "size_unit": "SHARES"},
])
def test_recommendation_action_size_contract_is_desk_specific(changes):
    with pytest.raises(PaperRecommendationApprovalError):
        _recommendation(**changes)
