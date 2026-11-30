import pytest

from financial_brain.learning.offline_rl_gate import (
    OfflineRLGateError,
    OfflineRLGateEvidence,
    OfflineRLStage,
    evaluate_offline_rl_gate,
)


def test_missing_or_failed_independent_oos_keeps_policy_research_only():
    missing = evaluate_offline_rl_gate(OfflineRLGateEvidence("a" * 64))
    assert missing.stage is OfflineRLStage.RESEARCH_ONLY
    assert "INDEPENDENT_OOS_EVIDENCE_MISSING" in missing.reasons
    failed = evaluate_offline_rl_gate(OfflineRLGateEvidence(
        "a" * 64, oos_report_sha256="b" * 64, oos_independent=True, oos_passed=False,
    ))
    assert failed.stage is OfflineRLStage.RESEARCH_ONLY
    assert failed.live_execution_allowed is False


def test_oos_success_only_advances_to_shadow_until_forward_gate_passes():
    evidence = OfflineRLGateEvidence(
        "a" * 64, oos_report_sha256="b" * 64, oos_independent=True, oos_passed=True,
    )
    report = evaluate_offline_rl_gate(evidence)
    assert report.stage is OfflineRLStage.SHADOW_ONLY
    assert report.reasons == ("PROSPECTIVE_FORWARD_EVIDENCE_MISSING",)
    assert report.live_execution_allowed is False


@pytest.mark.parametrize("kwargs, reason", [
    ({"forward_prospective": False, "forward_passed": True, "costs_reconciled": True},
     "passing forward gate requires prospective"),
    ({"forward_prospective": True, "forward_passed": True, "costs_reconciled": False},
     "passing forward gate requires prospective"),
])
def test_forward_pass_requires_prospective_cost_reconciled_receipt(kwargs, reason):
    with pytest.raises(OfflineRLGateError, match=reason):
        OfflineRLGateEvidence("a" * 64, oos_report_sha256="b" * 64,
                              oos_independent=True, oos_passed=True,
                              forward_report_sha256="c" * 64, **kwargs)


def test_forward_success_reaches_human_review_but_never_live_authorization():
    evidence = OfflineRLGateEvidence(
        "a" * 64, oos_report_sha256="b" * 64, oos_independent=True, oos_passed=True,
        forward_report_sha256="c" * 64, forward_prospective=True, forward_passed=True,
        costs_reconciled=True,
    )
    report = evaluate_offline_rl_gate(evidence)
    assert report.stage is OfflineRLStage.HUMAN_REVIEW_REQUIRED
    assert report.reasons == ("HUMAN_APPROVAL_REQUIRED",)
    approved = evaluate_offline_rl_gate(OfflineRLGateEvidence(
        "a" * 64, oos_report_sha256="b" * 64, oos_independent=True, oos_passed=True,
        forward_report_sha256="c" * 64, forward_prospective=True, forward_passed=True,
        costs_reconciled=True, human_approval_sha256="d" * 64,
    ))
    assert approved.live_execution_allowed is False
    assert "LIVE_AUTHORIZATION_STILL_EXTERNAL" in approved.reasons[0]


def test_policy_identity_and_evidence_flags_are_validated():
    with pytest.raises(OfflineRLGateError, match="SHA-256"):
        OfflineRLGateEvidence("bad")
    with pytest.raises(OfflineRLGateError, match="boolean"):
        OfflineRLGateEvidence("a" * 64, oos_independent=1)
