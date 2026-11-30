from __future__ import annotations

import pytest

from financial_brain.learning.uncertainty_sizing import (
    UncertaintySizingError,
    UncertaintySizingEvidence,
    decide_uncertainty_aware_size,
)


def test_bootstrap_and_stress_bounds_produce_budgeted_fractional_size():
    decision = decide_uncertainty_aware_size(UncertaintySizingEvidence(
        bootstrap_lower_return=0.04, bootstrap_upper_return=0.08,
        stress_lower_return=-0.12, transaction_cost_fraction=0.01,
        remaining_risk_budget_fraction=0.026, maximum_allocation_fraction=0.5,
    ))
    assert not decision.abstain
    assert decision.bootstrap_net_lower_bound == pytest.approx(0.03)
    assert decision.stress_net_lower_bound == pytest.approx(-0.13)
    assert decision.stress_loss_per_unit_fraction == pytest.approx(0.13)
    assert decision.allocation_fraction == pytest.approx(0.2)
    assert not decision.promotion_authorized


def test_weak_bootstrap_lower_bound_abstains_even_if_stress_is_favorable():
    decision = decide_uncertainty_aware_size(UncertaintySizingEvidence(
        bootstrap_lower_return=0.01, bootstrap_upper_return=0.1,
        stress_lower_return=0.05, transaction_cost_fraction=0.02,
        remaining_risk_budget_fraction=0.2, maximum_allocation_fraction=0.5,
        minimum_net_edge_fraction=0.0,
    ))
    assert decision.abstain and decision.allocation_fraction == 0.0
    assert decision.rejection_reasons == ("BOOTSTRAP_NET_LOWER_BOUND_BELOW_HURDLE",)


def test_no_risk_budget_abstains_and_no_stress_loss_uses_maximum():
    blocked = decide_uncertainty_aware_size(UncertaintySizingEvidence(
        0.05, 0.1, 0.0, 0.0, 0.0, 0.5,
    ))
    assert blocked.abstain and blocked.allocation_fraction == 0.0
    full = decide_uncertainty_aware_size(UncertaintySizingEvidence(
        0.05, 0.1, 0.03, 0.0, 0.2, 0.5,
    ))
    assert not full.abstain and full.allocation_fraction == 0.5


@pytest.mark.parametrize("evidence", [
    UncertaintySizingEvidence(0.1, 0.0, 0.0, 0.0, 0.1, 0.5),
    UncertaintySizingEvidence(0.1, 0.2, 0.0, -0.01, 0.1, 0.5),
    UncertaintySizingEvidence(float("nan"), 0.2, 0.0, 0.0, 0.1, 0.5),
    UncertaintySizingEvidence(0.1, 0.2, 0.0, 0.0, 0.1, 0.0),
])
def test_invalid_intervals_and_sizing_inputs_fail_closed(evidence):
    with pytest.raises(UncertaintySizingError):
        decide_uncertainty_aware_size(evidence)
