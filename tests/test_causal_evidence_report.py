from __future__ import annotations

import hashlib

import pytest

from financial_brain.research.causal_evidence_report import (
    AssociationEvidence,
    CausalEvidenceError,
    IdentificationAssessment,
    IdentificationMethod,
    MechanismHypothesis,
    build_causal_evidence_report,
)


SHA = hashlib.sha256(b"frozen evidence").hexdigest()
MECHANISM = MechanismHypothesis(
    "US semiconductor demand affects Indian component suppliers",
    "reported order growth", "higher demand precedes higher realized excess return",
    "no effect in unrelated sectors or before the source publication time",
)


def association() -> AssociationEvidence:
    return AssociationEvidence(SHA, SHA, 120, "predeclared panel regression", 0.12, -0.02, 0.26,
                               ("global risk appetite", "rupee moves", "sector beta"))


def test_mechanism_without_association_is_not_established():
    report = build_causal_evidence_report(
        hypothesis_id="us-india-demand", mechanism=MECHANISM, association=None,
        identification=IdentificationAssessment(IdentificationMethod.NONE, None, (), (), False))
    assert report["evidence_status"] == "MECHANISM_HYPOTHESIS_ONLY"
    assert report["conclusions"]["causal_claim_established"] is False
    assert report["proposed_mechanism"]["status"] == "PROPOSED_NOT_ESTABLISHED"


def test_positive_association_without_identification_remains_association():
    observed = AssociationEvidence(SHA, SHA, 250, "cross-sectional correlation", 0.4, 0.2, 0.6, ())
    report = build_causal_evidence_report(
        hypothesis_id="strong-correlation", mechanism=MECHANISM, association=observed,
        identification=IdentificationAssessment(IdentificationMethod.NONE, None, (), (), False))
    assert report["evidence_status"] == "OBSERVED_ASSOCIATION_CAUSALITY_UNIDENTIFIED"
    assert report["observed_association"]["causal_interpretation"] == "ASSOCIATION_ONLY"
    assert report["conclusions"]["causal_claim_established"] is False


def test_unreviewed_and_reviewed_designs_do_not_claim_causality():
    design = IdentificationAssessment(IdentificationMethod.DIFFERENCE_IN_DIFFERENCES,
                                       SHA, ("parallel trends",), ("pre-trend test passed",), False)
    report = build_causal_evidence_report(hypothesis_id="did", mechanism=MECHANISM,
                                          association=association(), identification=design)
    assert report["evidence_status"] == "IDENTIFICATION_DESIGN_REQUIRES_INDEPENDENT_REVIEW"
    reviewed = IdentificationAssessment(IdentificationMethod.RANDOMIZED, SHA,
                                        ("random assignment",), ("balance check passed",), True)
    report2 = build_causal_evidence_report(hypothesis_id="experiment", mechanism=MECHANISM,
                                           association=association(), identification=reviewed)
    assert report2["evidence_status"] == "CAUSAL_DESIGN_REVIEWED_NOT_CAUSAL_PROOF"
    assert report2["conclusions"]["causal_claim_established"] is False


def test_design_without_preregistration_assumptions_or_diagnostics_is_incomplete():
    design = IdentificationAssessment(IdentificationMethod.INSTRUMENTAL_VARIABLE,
                                       None, (), (), False)
    report = build_causal_evidence_report(hypothesis_id="weak-iv", mechanism=MECHANISM,
                                          association=association(), identification=design)
    assert report["evidence_status"] == "IDENTIFICATION_DESIGN_INCOMPLETE"


def test_invalid_association_interval_and_untyped_inputs_fail_closed():
    with pytest.raises(CausalEvidenceError, match="interval"):
        AssociationEvidence(SHA, SHA, 10, "test", 3, 0, 2, ())
    with pytest.raises(CausalEvidenceError, match="typed mechanism"):
        build_causal_evidence_report(hypothesis_id="bad", mechanism="mechanism", association=None,
                                     identification=IdentificationAssessment(
                                         IdentificationMethod.NONE, None, (), (), False))  # type: ignore[arg-type]
