from __future__ import annotations

from dataclasses import replace

import pytest

from financial_brain.learning.risk_model_guard import (
    RiskModelEvidence,
    RiskModelGuardError,
    evaluate_risk_model_guard,
)


def _evidence(**changes: object) -> RiskModelEvidence:
    base = RiskModelEvidence(
        covariance_available=True,
        expected_observations=100,
        observed_observations=100,
        minimum_observations=80,
        maximum_observed_correlation=0.55,
        maximum_allowed_correlation=0.8,
        estimated_tail_loss_fraction=0.04,
        estimated_tail_loss_uncertainty_fraction=0.01,
        risk_budget_fraction=0.06,
    )
    return replace(base, **changes)


def test_complete_healthy_evidence_is_paper_eligible_but_never_live_eligible() -> None:
    decision = evaluate_risk_model_guard(_evidence())

    assert decision.permitted_for_research_paper
    assert decision.reasons == ()
    assert decision.observation_coverage == 1.0
    assert decision.live_execution_allowed is False
    assert len(decision.evidence_sha256) == 64


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"covariance_available": False}, "COVARIANCE_MODEL_UNAVAILABLE"),
        ({"observed_observations": 99}, "RISK_OBSERVATIONS_MISSING"),
        ({"observed_observations": 79}, "RISK_OBSERVATION_FLOOR_NOT_MET"),
        ({"maximum_observed_correlation": 0.81}, "UNEXPECTED_POSITION_CORRELATION"),
        ({"maximum_observed_correlation": None}, "CORRELATION_ESTIMATE_MISSING"),
        ({"estimated_tail_loss_fraction": None}, "TAIL_LOSS_ESTIMATE_MISSING"),
        ({"estimated_tail_loss_uncertainty_fraction": None}, "TAIL_LOSS_UNCERTAINTY_MISSING"),
        ({"estimated_tail_loss_fraction": 0.05,
          "estimated_tail_loss_uncertainty_fraction": 0.02}, "TAIL_RISK_BUDGET_BREACHED"),
        ({"model_errors": ("covariance solver failed",)}, "RISK_MODEL_ERROR:covariance solver failed"),
    ],
)
def test_each_model_failure_or_budget_breach_blocks(changes: dict[str, object], reason: str) -> None:
    decision = evaluate_risk_model_guard(_evidence(**changes))

    assert not decision.permitted_for_research_paper
    assert reason in decision.reasons
    assert decision.live_execution_allowed is False


def test_multiple_failures_are_reported_together_with_stable_evidence_hash() -> None:
    evidence = _evidence(
        covariance_available=False,
        observed_observations=70,
        maximum_observed_correlation=0.95,
        estimated_tail_loss_fraction=0.2,
        estimated_tail_loss_uncertainty_fraction=0.01,
        model_errors=("matrix not positive semidefinite",),
    )

    first = evaluate_risk_model_guard(evidence)
    second = evaluate_risk_model_guard(evidence)

    assert not first.permitted_for_research_paper
    assert {
        "COVARIANCE_MODEL_UNAVAILABLE",
        "RISK_OBSERVATIONS_MISSING",
        "RISK_OBSERVATION_FLOOR_NOT_MET",
        "UNEXPECTED_POSITION_CORRELATION",
        "TAIL_RISK_BUDGET_BREACHED",
        "RISK_MODEL_ERROR:matrix not positive semidefinite",
    }.issubset(first.reasons)
    assert first.evidence_sha256 == second.evidence_sha256


@pytest.mark.parametrize(
    "changes",
    [
        {"expected_observations": 0},
        {"observed_observations": 101},
        {"maximum_allowed_correlation": float("nan")},
        {"maximum_observed_correlation": float("inf")},
        {"risk_budget_fraction": 0.0},
        {"estimated_tail_loss_fraction": -0.1},
        {"estimated_tail_loss_uncertainty_fraction": -0.1},
        {"model_errors": (" ",)},
    ],
)
def test_malformed_or_non_finite_model_evidence_is_rejected(changes: dict[str, object]) -> None:
    with pytest.raises(RiskModelGuardError):
        evaluate_risk_model_guard(_evidence(**changes))


def test_non_typed_evidence_is_rejected() -> None:
    with pytest.raises(RiskModelGuardError):
        evaluate_risk_model_guard({})  # type: ignore[arg-type]
