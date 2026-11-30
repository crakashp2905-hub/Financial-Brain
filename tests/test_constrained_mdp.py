from __future__ import annotations

import pytest

from financial_brain.learning.constrained_mdp import (
    ConstrainedIQLTransition,
    ConstrainedMDPError,
    constrained_mdp_step,
    fit_constrained_tabular_iql,
    update_lagrange_multiplier,
)


def test_lagrangian_penalizes_constraint_violation_only_for_research_objective():
    below = constrained_mdp_step(economic_reward=1.0, risk_cost=0.5, risk_limit=1.0,
                                 lagrange_multiplier=2.0)
    above = constrained_mdp_step(economic_reward=1.0, risk_cost=1.5, risk_limit=1.0,
                                 lagrange_multiplier=2.0)
    assert below.research_objective == 1.0
    assert above.research_objective == 0.0
    assert below.action_permitted and above.action_permitted
    assert below.research_only and not below.promotion_authorized


def test_hard_governor_reason_blocks_even_when_lagrangian_objective_is_positive():
    step = constrained_mdp_step(economic_reward=10.0, risk_cost=0.0, risk_limit=1.0,
                                lagrange_multiplier=100.0,
                                hard_risk_reasons=("MAX_DAILY_LOSS",))
    assert step.research_objective == 10.0
    assert not step.action_permitted
    assert step.hard_risk_reasons == ("MAX_DAILY_LOSS",)


@pytest.mark.parametrize("cost,expected", [(2.0, 1.5), (0.0, 0.5), (10.0, 3.0)])
def test_dual_ascent_is_projected_to_zero_and_maximum(cost, expected):
    result = update_lagrange_multiplier(current=1.0, observed_risk_cost=cost,
                                        risk_limit=1.0, dual_learning_rate=0.5,
                                        maximum_multiplier=3.0)
    assert result == pytest.approx(expected)


def test_invalid_lagrangian_and_dual_inputs_fail_closed():
    with pytest.raises(ConstrainedMDPError):
        constrained_mdp_step(economic_reward=float("nan"), risk_cost=1.0,
                             risk_limit=1.0, lagrange_multiplier=1.0)
    with pytest.raises(ConstrainedMDPError):
        constrained_mdp_step(economic_reward=1.0, risk_cost=1.0, risk_limit=1.0,
                             lagrange_multiplier=1.0, hard_risk_reasons=["BLOCK"])
    with pytest.raises(ConstrainedMDPError):
        update_lagrange_multiplier(current=4.0, observed_risk_cost=1.0,
                                   risk_limit=1.0, dual_learning_rate=0.1,
                                   maximum_multiplier=3.0)


def test_constrained_iql_trains_on_penalized_reward_but_hard_gate_filters_independently():
    rows = (
        ConstrainedIQLTransition("s", "high-return-high-risk", 10.0, 2.0, 0.0, None, True),
        ConstrainedIQLTransition("s", "lower-risk", 2.0, 0.0, 0.0, None, True),
    )
    gate = {("s", "high-return-high-risk"): (), ("s", "lower-risk"): ()}
    economic = fit_constrained_tabular_iql(rows, hard_risk_reasons=gate,
                                           lagrange_multiplier=0.0, iterations=2)
    constrained = fit_constrained_tabular_iql(rows, hard_risk_reasons=gate,
                                              lagrange_multiplier=5.0, iterations=2)
    assert economic.learner.q_values[("s", "high-return-high-risk")] == pytest.approx(10.0)
    assert constrained.learner.q_values[("s", "high-return-high-risk")] == pytest.approx(0.0)
    assert constrained.learner.q_values[("s", "lower-risk")] == pytest.approx(2.0)
    assert constrained.permitted_action_probabilities["s"]["lower-risk"] > (
        constrained.permitted_action_probabilities["s"]["high-return-high-risk"]
    )
    assert constrained.research_only and not constrained.promotion_authorized

    # The learner gives the high-risk action a positive objective at lambda=0, but
    # the independent governor's reason removes it from the eligible action set.
    blocked = fit_constrained_tabular_iql(
        rows, hard_risk_reasons={("s", "high-return-high-risk"): ("DAILY_LOSS_LIMIT",),
                                 ("s", "lower-risk"): ()},
        lagrange_multiplier=0.0, iterations=2,
    )
    assert blocked.learner.q_values[("s", "high-return-high-risk")] == pytest.approx(10.0)
    assert blocked.permitted_action_probabilities["s"] == {"lower-risk": 1.0}


def test_constrained_iql_fails_closed_when_independent_gate_evidence_is_incomplete():
    rows = (ConstrainedIQLTransition("s", "A", 1.0, 0.0, 0.0, None, True),)
    with pytest.raises(ConstrainedMDPError, match="required for every logged action"):
        fit_constrained_tabular_iql(rows, hard_risk_reasons={}, lagrange_multiplier=1.0)
