from __future__ import annotations

import pytest
from dataclasses import replace

from financial_brain.learning.uncertainty_sizing import (
    PolicyStressOutcome,
    UncertaintySizingError,
    UncertaintySizingEvidence,
    decide_uncertainty_aware_size,
    study_uncertainty_aware_policy_size,
)
from financial_brain.learning.q_uncertainty import BootstrapQObservation, bootstrap_q_uncertainty
from financial_brain.learning.stress_scenarios import (
    HistoricalStressBlock, build_stress_scenario_family,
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


def _uncertainty_fixture(minimum_episodes=20):
    observations = tuple(BootstrapQObservation(
        f"episode-{index}", "state", "BUY", 0.04 + (index % 5) * .001,
        True, f"{index + 1:064x}", horizon_sessions=4,
    ) for index in range(20))
    bootstrap = bootstrap_q_uncertainty(
        observations=observations, support={"state": frozenset({"BUY"})},
        minimum_independent_episodes=minimum_episodes, resamples=200, seed=17,
    )
    family = build_stress_scenario_family(blocks=(HistoricalStressBlock(
        "hist-1", "a" * 64, (.03, -.04, .02, -.01), (.1, .1, .1, .1), 1,
    ),))
    outcomes = tuple(PolicyStressOutcome(
        scenario.scenario_id, scenario.scenario_sha256,
        -0.12 if scenario.kind == "CRASH" else -0.03, True, horizon_sessions=4,
    ) for scenario in family.scenarios)
    return bootstrap, family, outcomes


def test_source_bound_bootstrap_and_complete_stress_family_drive_sizing_receipt():
    bootstrap, family, outcomes = _uncertainty_fixture()
    report = study_uncertainty_aware_policy_size(
        bootstrap_report=bootstrap, stress_family=family, stress_outcomes=outcomes,
        state="state", action="BUY", transaction_cost_fraction=.01,
        remaining_risk_budget_fraction=.026, maximum_allocation_fraction=.5,
    )
    assert not report.abstain
    assert report.scenarios_covered == len(family.scenarios) == 5
    assert report.stress_lower_return == pytest.approx(-.12)
    assert report.allocation_fraction > 0
    assert report.decision is not None and not report.decision.promotion_authorized
    assert report.bootstrap_report_sha256 == bootstrap.report_sha256
    assert report.stress_family_sha256 == family.family_sha256


def test_missing_bootstrap_support_or_stress_cost_evidence_abstains():
    bootstrap, family, outcomes = _uncertainty_fixture(minimum_episodes=25)
    insufficient = study_uncertainty_aware_policy_size(
        bootstrap_report=bootstrap, stress_family=family, stress_outcomes=outcomes,
        state="state", action="BUY", transaction_cost_fraction=.01,
        remaining_risk_budget_fraction=.2, maximum_allocation_fraction=.5,
    )
    assert insufficient.abstain and insufficient.allocation_fraction == 0
    assert "BOOTSTRAP_INTERVAL_OR_COST_EVIDENCE_UNAVAILABLE" in insufficient.rejection_reasons

    bootstrap, family, outcomes = _uncertainty_fixture()
    unaudited = tuple(PolicyStressOutcome(row.scenario_id, row.scenario_sha256,
                                          row.gross_return, index != 0, row.horizon_sessions)
                      for index, row in enumerate(outcomes))
    blocked = study_uncertainty_aware_policy_size(
        bootstrap_report=bootstrap, stress_family=family, stress_outcomes=unaudited,
        state="state", action="BUY", transaction_cost_fraction=.01,
        remaining_risk_budget_fraction=.2, maximum_allocation_fraction=.5,
    )
    assert blocked.abstain and blocked.allocation_fraction == 0
    assert "STRESS_COST_RECONCILIATION_INCOMPLETE" in blocked.rejection_reasons


def test_stress_family_outcomes_must_be_complete_and_hash_matched():
    bootstrap, family, outcomes = _uncertainty_fixture()
    with pytest.raises(UncertaintySizingError, match="cover each family scenario"):
        study_uncertainty_aware_policy_size(
            bootstrap_report=bootstrap, stress_family=family, stress_outcomes=outcomes[:-1],
            state="state", action="BUY", transaction_cost_fraction=.01,
            remaining_risk_budget_fraction=.2, maximum_allocation_fraction=.5,
        )
    corrupted = (PolicyStressOutcome(outcomes[0].scenario_id, "b" * 64,
                                    outcomes[0].gross_return, True,
                                    outcomes[0].horizon_sessions), *outcomes[1:])
    with pytest.raises(UncertaintySizingError, match="scenario hash"):
        study_uncertainty_aware_policy_size(
            bootstrap_report=bootstrap, stress_family=family, stress_outcomes=corrupted,
            state="state", action="BUY", transaction_cost_fraction=.01,
            remaining_risk_budget_fraction=.2, maximum_allocation_fraction=.5,
        )
    with pytest.raises(UncertaintySizingError, match="scenario family"):
        study_uncertainty_aware_policy_size(
            bootstrap_report=bootstrap, stress_family=replace(family, family_sha256="0" * 64),
            stress_outcomes=outcomes, state="state", action="BUY",
            transaction_cost_fraction=.01, remaining_risk_budget_fraction=.2,
            maximum_allocation_fraction=.5,
        )


def test_bootstrap_stress_and_policy_outcome_horizons_must_match():
    bootstrap, family, outcomes = _uncertainty_fixture()
    short_horizon_bootstrap = bootstrap_q_uncertainty(
        observations=tuple(BootstrapQObservation(
            f"episode-{index}", "state", "BUY", .05, True, f"{index + 1:064x}",
            horizon_sessions=3,
        ) for index in range(20)),
        support={"state": frozenset({"BUY"})}, minimum_independent_episodes=20,
        resamples=200, seed=17,
    )
    with pytest.raises(UncertaintySizingError, match="horizons must match"):
        study_uncertainty_aware_policy_size(
            bootstrap_report=short_horizon_bootstrap, stress_family=family, stress_outcomes=outcomes,
            state="state", action="BUY", transaction_cost_fraction=.01,
            remaining_risk_budget_fraction=.2, maximum_allocation_fraction=.5,
        )
    bootstrap, family, outcomes = _uncertainty_fixture()
    wrong_outcome = (PolicyStressOutcome(
        outcomes[0].scenario_id, outcomes[0].scenario_sha256,
        outcomes[0].gross_return, outcomes[0].costs_reconciled, horizon_sessions=3,
    ), *outcomes[1:])
    with pytest.raises(UncertaintySizingError, match="financial fields"):
        study_uncertainty_aware_policy_size(
            bootstrap_report=bootstrap, stress_family=family, stress_outcomes=wrong_outcome,
            state="state", action="BUY", transaction_cost_fraction=.01,
            remaining_risk_budget_fraction=.2, maximum_allocation_fraction=.5,
        )
