from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.agents.contracts import EvidenceRef
from financial_brain.agents.outcomes import (
    OutcomeEvidenceTier,
    ResearchOutcome,
    ResearchOutcomeError,
    ResearchOutcomeStatus,
)


NOW = datetime(2026, 11, 29, 10, tzinfo=timezone.utc)


def evidence(*, available_at: datetime = NOW) -> EvidenceRef:
    return EvidenceRef("evaluation-report", "a" * 64, available_at, "paper-evaluator")


def outcome(status: ResearchOutcomeStatus, tier: OutcomeEvidenceTier, **changes) -> ResearchOutcome:
    values = {
        "hypothesis_id": "hypothesis-1", "status": status, "evaluated_at_utc": NOW,
        "evidence_tier": tier, "evidence_refs": (evidence(),), "reason_codes": ("EVALUATION_RECORDED",),
    }
    values.update(changes)
    return ResearchOutcome(**values)


@pytest.mark.parametrize("status", list(ResearchOutcomeStatus))
def test_closed_outcome_vocabulary_is_typed_and_never_grants_promotion(status):
    tier = (OutcomeEvidenceTier.LOCAL_PAPER if status is ResearchOutcomeStatus.PAPER_CONFIRMED
            else OutcomeEvidenceTier.REPLAY)
    changes = ({"missing_evidence": ("PROSPECTIVE_COHORT",)}
               if status is ResearchOutcomeStatus.INSUFFICIENT_EVIDENCE else {})
    record = outcome(status, tier, **changes).machine_record()
    assert record["status"] == status.value
    assert record["promotion_authority"] is False
    assert len(record["record_sha256"]) == 64


def test_insufficient_evidence_requires_explicit_gaps_and_can_record_no_available_refs():
    record = outcome(
        ResearchOutcomeStatus.INSUFFICIENT_EVIDENCE, OutcomeEvidenceTier.REPLAY,
        evidence_refs=(), missing_evidence=("PROSPECTIVE_COHORT",),
    )
    assert record.machine_record()["evidence_refs"] == []
    with pytest.raises(ResearchOutcomeError, match="list the missing evidence"):
        outcome(ResearchOutcomeStatus.INSUFFICIENT_EVIDENCE, OutcomeEvidenceTier.REPLAY, evidence_refs=())


def test_fixture_cannot_be_promoted_to_candidate_or_paper_confirmed():
    with pytest.raises(ResearchOutcomeError, match="fixture evidence"):
        outcome(ResearchOutcomeStatus.CANDIDATE, OutcomeEvidenceTier.FIXTURE)
    with pytest.raises(ResearchOutcomeError, match="requires prospective paper"):
        outcome(ResearchOutcomeStatus.PAPER_CONFIRMED, OutcomeEvidenceTier.REPLAY)


def test_outcomes_reject_lookahead_and_empty_reason_codes():
    with pytest.raises(ResearchOutcomeError, match="unavailable"):
        outcome(ResearchOutcomeStatus.FAIL, OutcomeEvidenceTier.REPLAY,
                evidence_refs=(evidence(available_at=NOW + timedelta(seconds=1)),))
    with pytest.raises(ResearchOutcomeError, match="reason code"):
        outcome(ResearchOutcomeStatus.NO_EDGE, OutcomeEvidenceTier.REPLAY, reason_codes=())
