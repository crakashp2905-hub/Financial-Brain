from __future__ import annotations

import base64
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.agents.independent_reproduction import (
    BaselineEvidence,
    CandidateIdentity,
    EvaluatorTrustRoot,
    IndependentReproductionError,
    IndependentReproductionReceipt,
    receipt_signing_message,
    verify_independent_baseline,
)
from financial_brain.agents.research_campaign import Campaign
from financial_brain.forward_edge.approvals import Approval

cryptography = pytest.importorskip("cryptography")
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def _digest(char: str) -> str:
    return char * 64


def evidence():
    candidate = CandidateIdentity("candidate-2", "agent-1", _digest("a"))
    baseline = BaselineEvidence("baseline-1", "researcher-1", _digest("b"), _digest("c"),
                                _digest("d"), _digest("e"), _digest("f"), _digest("1"))
    receipt = IndependentReproductionReceipt(
        baseline_hypothesis_id=baseline.hypothesis_id,
        algorithm_sha256=baseline.algorithm_sha256,
        protocol_sha256=baseline.protocol_sha256,
        dataset_manifest_sha256=baseline.dataset_manifest_sha256,
        environment_lock_sha256=baseline.environment_lock_sha256,
        runner_sha256=baseline.runner_sha256,
        result_sha256=baseline.result_sha256,
        evaluator_id="reviewer-3", key_id="reviewer-key-v1",
        attested_at_utc="2026-11-29T10:00:00Z", signature_b64="",
    )
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
    )
    receipt = replace(receipt, signature_b64=base64.b64encode(
        private_key.sign(receipt_signing_message(receipt))
    ).decode("ascii"))
    root = EvaluatorTrustRoot("reviewer-3", "reviewer-key-v1", base64.b64encode(public_key).decode("ascii"))
    return candidate, baseline, receipt, {("reviewer-3", "reviewer-key-v1"): root}


def test_signed_independent_baseline_reproduction_only_unlocks_human_review() -> None:
    candidate, baseline, receipt, roots = evidence()
    report = verify_independent_baseline(candidate=candidate, baseline=baseline,
                                         receipt=receipt, trust_roots=roots)
    assert report["baseline_reproduction_verified"] is True
    assert report["novelty_status"] == "ELIGIBLE_FOR_HUMAN_REVIEW"
    assert report["scientific_novelty_accepted"] is False
    assert len(report["report_sha256"]) == 64


@pytest.mark.parametrize("field", [
    "algorithm_sha256", "protocol_sha256", "dataset_manifest_sha256", "environment_lock_sha256",
    "runner_sha256", "result_sha256",
])
def test_receipt_must_reproduce_exact_registered_baseline(field: str) -> None:
    candidate, baseline, receipt, roots = evidence()
    receipt = replace(receipt, **{field: _digest("9")})
    with pytest.raises(IndependentReproductionError, match="does not match registered baseline"):
        verify_independent_baseline(candidate=candidate, baseline=baseline,
                                   receipt=receipt, trust_roots=roots)


def test_receipt_requires_pinned_external_key_and_valid_signature() -> None:
    candidate, baseline, receipt, roots = evidence()
    with pytest.raises(IndependentReproductionError, match="not present in the pinned trust roots"):
        verify_independent_baseline(candidate=candidate, baseline=baseline, receipt=receipt, trust_roots={})
    tampered = replace(receipt, signature_b64=base64.b64encode(b"bad-signature").decode("ascii"))
    with pytest.raises(IndependentReproductionError, match="signature is invalid"):
        verify_independent_baseline(candidate=candidate, baseline=baseline, receipt=tampered, trust_roots=roots)


def test_evaluator_must_be_independent_and_candidate_must_be_distinct() -> None:
    candidate, baseline, receipt, roots = evidence()
    with pytest.raises(IndependentReproductionError, match="differ from candidate and baseline authors"):
        verify_independent_baseline(candidate=candidate, baseline=baseline,
                                     receipt=replace(receipt, evaluator_id=candidate.author_id), trust_roots=roots)
    with pytest.raises(IndependentReproductionError, match="must differ from the registered baseline"):
        verify_independent_baseline(candidate=replace(candidate, algorithm_sha256=baseline.algorithm_sha256),
                                    baseline=baseline, receipt=receipt, trust_roots=roots)


def test_campaign_records_failed_gate_and_never_accepts_novelty() -> None:
    candidate, baseline, receipt, roots = evidence()
    campaign = Campaign()
    report = campaign.assess_novelty(candidate=candidate, baseline=baseline, receipt=receipt, trust_roots={})
    assert report["novelty_status"] == "BLOCKED"
    assert report["scientific_novelty_accepted"] is False
    assert campaign.events[-1]["kind"] == "BASELINE_REPRODUCTION_BLOCKED"
    assert campaign.verify_trace()

    campaign = Campaign()
    report = campaign.assess_novelty(candidate=candidate, baseline=baseline, receipt=receipt, trust_roots=roots)
    assert report["novelty_status"] == "ELIGIBLE_FOR_HUMAN_REVIEW"
    assert report["scientific_novelty_accepted"] is False
    assert campaign.events[-1]["kind"] == "BASELINE_REPRODUCTION_VERIFIED"
    assert campaign.verify_trace()


def test_novelty_acceptance_rechecks_receipt_and_requires_scoped_human_approval() -> None:
    candidate, baseline, receipt, roots = evidence()
    campaign = Campaign()
    gate = campaign.assess_novelty(candidate=candidate, baseline=baseline,
                                   receipt=receipt, trust_roots=roots)
    now = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
    approval = Approval(
        kind="SCIENTIFIC_NOVELTY", subject=candidate.hypothesis_id,
        scope_sha256=gate["report_sha256"], actor_id="Ramesh Reviewer", actor_type="human",
        approved_at_utc=now - timedelta(minutes=1), expires_at_utc=now + timedelta(hours=1),
    )
    accepted = campaign.accept_novelty(candidate=candidate, baseline=baseline, receipt=receipt,
                                       trust_roots=roots, gate_report=gate,
                                       human_approval=approval, now=now)
    assert accepted["scientific_novelty_accepted"] is True
    assert accepted["novelty_status"] == "ACCEPTED_AFTER_HUMAN_REVIEW"
    assert accepted["human_approval"]["reviewer_id"] == "Ramesh Reviewer"
    assert campaign.events[-1]["kind"] == "SCIENTIFIC_NOVELTY_ACCEPTED"
    assert campaign.verify_trace()
    with pytest.raises(ValueError, match="already accepted"):
        campaign.accept_novelty(candidate=candidate, baseline=baseline, receipt=receipt,
                                trust_roots=roots, gate_report=gate,
                                human_approval=approval, now=now)

    retry_campaign = Campaign()
    forged = {**gate, "baseline_reproduction_verified": False}
    with pytest.raises(ValueError, match="not verified"):
        retry_campaign.accept_novelty(candidate=candidate, baseline=baseline, receipt=receipt,
                                      trust_roots=roots, gate_report=forged,
                                      human_approval=approval, now=now)

    wrong_scope = replace(approval, scope_sha256="0" * 64)
    with pytest.raises(ValueError, match="human novelty approval rejected"):
        retry_campaign.accept_novelty(candidate=candidate, baseline=baseline, receipt=receipt,
                                      trust_roots=roots, gate_report=gate,
                                      human_approval=wrong_scope, now=now)
