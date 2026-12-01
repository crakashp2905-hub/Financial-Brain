from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from financial_brain.research.strategy_alternative_explanations import (
    AlternativeCategory, AlternativeExplanation, AlternativeExplanationError,
    AuditDisposition, CandidateAlternativePlan, CorporateActionAuditEvidence,
    CorporateActionCheck, CorporateActionPriceAudit, ExplanationDisposition,
)


AS_OF = datetime(2025, 1, 1, tzinfo=UTC)


def _alternative(alternative_id: str, category: AlternativeCategory) -> AlternativeExplanation:
    return AlternativeExplanation(alternative_id, category,
        f"{category.value} could explain the apparent return pattern",
        f"Recompute using an independently sourced point-in-time {category.value} audit",
        "a" * 64)


def _audit_evidence(check: CorporateActionCheck) -> CorporateActionAuditEvidence:
    return CorporateActionAuditEvidence(check, AuditDisposition.PASS, "b" * 64, 100,
                                        AS_OF, AS_OF - timedelta(seconds=1))


def test_candidate_plan_requires_specific_corporate_action_and_adjusted_price_alternatives():
    plan = CandidateAlternativePlan("c" * 64, (
        _alternative("corp-action", AlternativeCategory.CORPORATE_ACTION),
        _alternative("adjusted-price", AlternativeCategory.ADJUSTED_PRICE_ARTIFACT),
        _alternative("liquidity", AlternativeCategory.LIQUIDITY_OR_CAPACITY),
    ))
    assert len(plan.sha256()) == 64
    with pytest.raises(AlternativeExplanationError, match="corporate-action and adjusted-price"):
        CandidateAlternativePlan("c" * 64, (
            _alternative("x", AlternativeCategory.LIQUIDITY_OR_CAPACITY),
            _alternative("y", AlternativeCategory.MARKET_REGIME),
        ))


def test_explanation_result_requires_hash_bound_evidence_and_minimum_observations():
    with pytest.raises(AlternativeExplanationError, match="at least three"):
        replace(_alternative("corp-action", AlternativeCategory.CORPORATE_ACTION),
                disposition=ExplanationDisposition.REJECTED_BY_EVIDENCE,
                evidence_sha256="d" * 64, observations=2)
    tested = replace(_alternative("corp-action", AlternativeCategory.CORPORATE_ACTION),
        disposition=ExplanationDisposition.REJECTED_BY_EVIDENCE,
        evidence_sha256="d" * 64, observations=30)
    assert tested.disposition is ExplanationDisposition.REJECTED_BY_EVIDENCE


def test_corporate_action_adjusted_price_audit_requires_all_point_in_time_checks():
    checks = tuple(_audit_evidence(check) for check in CorporateActionCheck)
    audit = CorporateActionPriceAudit("1" * 64, "2" * 64, "3" * 64,
                                      "4" * 64, AS_OF, checks)
    assert audit.passed
    assert not audit.missing_checks
    assert len(audit.sha256()) == 64
    incomplete = replace(audit, checks=checks[:-1])
    assert not incomplete.passed
    assert incomplete.missing_checks == (tuple(CorporateActionCheck)[-1],)
    failing = replace(audit, checks=checks[:-1] + (
        replace(checks[-1], disposition=AuditDisposition.UNKNOWN),
    ))
    assert not failing.passed


def test_audit_rejects_evidence_available_after_the_frozen_cutoff():
    with pytest.raises(AlternativeExplanationError, match="unavailable at the audit cutoff"):
        CorporateActionAuditEvidence(CorporateActionCheck.POINT_IN_TIME_ADJUSTMENT_FACTOR,
            AuditDisposition.PASS, "b" * 64, 1, AS_OF, AS_OF + timedelta(seconds=1))
