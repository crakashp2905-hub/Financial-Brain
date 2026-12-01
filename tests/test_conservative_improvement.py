from __future__ import annotations

import pytest

from financial_brain.learning.conservative_improvement import (
    ConservativeGateError,
    ConservativeImprovementEvidence,
    FallbackAction,
    decide_conservative_improvement,
)


def test_candidate_must_clear_lcb_cost_and_evaluation_error():
    evidence = ConservativeImprovementEvidence("challenger", 0.10, 0.01, 2.0, 0.03, 0.02, "champion")
    decision = decide_conservative_improvement(evidence)
    assert decision.lower_confidence_bound == pytest.approx(0.08)
    assert decision.required_improvement == pytest.approx(0.05)
    assert decision.selected_action is FallbackAction.CANDIDATE
    assert decision.candidate_accepted and not decision.promotion_authorized


def test_uncertain_lift_falls_back_to_champion():
    evidence = ConservativeImprovementEvidence("candidate", 0.06, 0.02, 2.0, 0.01, 0.02, "incumbent")
    decision = decide_conservative_improvement(evidence)
    assert decision.lower_confidence_bound == pytest.approx(0.02)
    assert decision.selected_action is FallbackAction.CHAMPION
    assert decision.selected_policy_id == "incumbent"
    assert not decision.candidate_accepted


def test_uncertain_lift_without_champion_falls_back_to_cash():
    evidence = ConservativeImprovementEvidence("candidate", 0.01, 0.03, 2.0, 0.0, 0.0)
    decision = decide_conservative_improvement(evidence)
    assert decision.selected_action is FallbackAction.CASH
    assert decision.selected_policy_id is None


def test_equality_does_not_pass_strict_conservative_gate():
    decision = decide_conservative_improvement(
        ConservativeImprovementEvidence("candidate", 0.05, 0.0, 1.0, 0.03, 0.02, "champion")
    )
    assert decision.lower_confidence_bound == decision.required_improvement
    assert not decision.candidate_accepted
    assert decision.selected_action is FallbackAction.CHAMPION


@pytest.mark.parametrize("kwargs", [
    {"standard_error": -0.1}, {"confidence_multiplier": 0.0},
    {"incremental_cost": -0.1}, {"evaluation_error_bound": -0.1},
    {"estimated_improvement": float("nan")},
])
def test_invalid_estimate_uncertainty_and_penalty_fail_closed(kwargs):
    values = dict(candidate_id="candidate", estimated_improvement=0.1, standard_error=0.01,
                  confidence_multiplier=2.0, incremental_cost=0.01,
                  evaluation_error_bound=0.01)
    values.update(kwargs)
    with pytest.raises(ConservativeGateError):
        ConservativeImprovementEvidence(**values)
