import pytest

from financial_brain.learning.offline_rl_gate import (
    OfflineRLGateError,
    OfflineRLGateEvidence,
    OfflineRLStage,
    evaluate_offline_rl_gate,
)


def _risk_evidence():
    return {
        "risk_report_sha256": "e" * 64,
        "cvar_loss_fraction": 0.05,
        "cvar_uncertainty_fraction": 0.01,
        "risk_budget_fraction": 0.08,
        "worst_episode_loss_fraction": 0.10,
        "maximum_episode_loss_fraction": 0.15,
    }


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
        **_risk_evidence(),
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
        costs_reconciled=True, **_risk_evidence(),
    )
    report = evaluate_offline_rl_gate(evidence)
    assert report.stage is OfflineRLStage.HUMAN_REVIEW_REQUIRED
    assert report.reasons == ("HUMAN_APPROVAL_REQUIRED",)
    approved = evaluate_offline_rl_gate(OfflineRLGateEvidence(
        "a" * 64, oos_report_sha256="b" * 64, oos_independent=True, oos_passed=True,
        forward_report_sha256="c" * 64, forward_prospective=True, forward_passed=True,
        costs_reconciled=True, human_approval_sha256="d" * 64, **_risk_evidence(),
    ))
    assert approved.live_execution_allowed is False
    assert "LIVE_AUTHORIZATION_STILL_EXTERNAL" in approved.reasons[0]


def test_policy_identity_and_evidence_flags_are_validated():
    with pytest.raises(OfflineRLGateError, match="SHA-256"):
        OfflineRLGateEvidence("bad")
    with pytest.raises(OfflineRLGateError, match="boolean"):
        OfflineRLGateEvidence("a" * 64, oos_independent=1)


@pytest.mark.parametrize(
    "risk, reason",
    [
        ({"cvar_uncertainty_fraction": 0.04}, "UPPER_CVAR_EXCEEDS_RISK_BUDGET"),
        ({"worst_episode_loss_fraction": 0.20}, "CATASTROPHIC_EPISODE_LOSS_EXCEEDS_CAP"),
    ],
)
def test_small_average_edge_cannot_override_tail_budget_or_catastrophic_loss(risk, reason):
    evidence = OfflineRLGateEvidence(
        "a" * 64, oos_report_sha256="b" * 64, oos_independent=True, oos_passed=True,
        forward_report_sha256="c" * 64, forward_prospective=True, forward_passed=True,
        costs_reconciled=True, **(_risk_evidence() | risk),
    )

    report = evaluate_offline_rl_gate(evidence)

    assert report.stage is OfflineRLStage.RESEARCH_ONLY
    assert reason in report.reasons
    assert report.live_execution_allowed is False


def test_oos_success_without_tail_risk_report_cannot_advance_to_shadow():
    report = evaluate_offline_rl_gate(OfflineRLGateEvidence(
        "a" * 64, oos_report_sha256="b" * 64, oos_independent=True, oos_passed=True,
    ))

    assert report.stage is OfflineRLStage.RESEARCH_ONLY
    assert "TAIL_RISK_BUDGET_EVIDENCE_MISSING" in report.reasons


def test_tail_risk_fields_require_complete_hashed_valid_evidence():
    with pytest.raises(OfflineRLGateError, match="hashed report"):
        OfflineRLGateEvidence("a" * 64, cvar_loss_fraction=0.05)
    with pytest.raises(OfflineRLGateError, match="finite fractions"):
        OfflineRLGateEvidence("a" * 64, **(_risk_evidence() | {"risk_budget_fraction": float("nan")}))
