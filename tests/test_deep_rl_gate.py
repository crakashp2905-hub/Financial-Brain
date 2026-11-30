from decimal import Decimal

import pytest

from financial_brain.forward_edge.evidence_labels import EvidenceClass
from financial_brain.learning.deep_rl_gate import (
    DeepRLGateError, DeepRLGateStatus, DeepRLPrerequisiteEvidence, EvidenceFamily,
    assess_deep_rl_entry,
)


def evidence(*, kind=EvidenceClass.PROSPECTIVELY_OBSERVED_SESSION,
             alpha=Decimal("1.5"), effective=120.0, sessions=70):
    return DeepRLPrerequisiteEvidence(
        EvidenceFamily.SIMPLE_POLICY, kind, alpha, effective, sessions,
        "a" * 64, "b" * 64, "c" * 64,
    )


def test_deep_rl_entry_requires_positive_after_cost_evidence_and_realistic_support():
    result = assess_deep_rl_entry(evidence())
    assert result.status is DeepRLGateStatus.ALLOWED_FOR_RESEARCH
    assert result.reasons == ()
    assert len(result.evidence_sha256) == len(result.decision_sha256) == 64


def test_backtest_or_local_paper_cannot_open_deep_rl_gate():
    result = assess_deep_rl_entry(evidence(kind=EvidenceClass.HISTORICAL_REPLAY))
    assert result.status is DeepRLGateStatus.BLOCKED
    assert "NON_PROSPECTIVE_EVIDENCE" in result.reasons
    local = assess_deep_rl_entry(evidence(kind=EvidenceClass.LOCAL_PAPER))
    assert "NON_PROSPECTIVE_EVIDENCE" in local.reasons


def test_deep_rl_gate_reports_advantage_and_sample_shortfalls_independently():
    result = assess_deep_rl_entry(evidence(alpha=Decimal("-0.1"), effective=25, sessions=12))
    assert result.status is DeepRLGateStatus.BLOCKED
    assert set(result.reasons) == {
        "AFTER_COST_ADVANTAGE_NOT_DEMONSTRATED", "EFFECTIVE_SAMPLE_TOO_SMALL",
        "INDEPENDENT_SESSION_SAMPLE_TOO_SMALL",
    }


def test_deep_rl_gate_rejects_unrealistic_threshold_configuration():
    with pytest.raises(DeepRLGateError, match="positive and finite"):
        assess_deep_rl_entry(evidence(), minimum_effective_observations=0)
