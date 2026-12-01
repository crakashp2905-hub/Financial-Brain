import hashlib
from dataclasses import replace

import pytest

from financial_brain.learning.q_uncertainty import (
    BootstrapQObservation,
    QUncertaintyError,
    bootstrap_q_uncertainty,
    verify_q_uncertainty_report,
)


def observations(values, *, action="LONG", costs=True):
    return tuple(BootstrapQObservation(
        f"episode-{index}", "s", action, value, costs,
        hashlib.sha256(f"episode-{index}:{action}".encode()).hexdigest(),
        1,
    ) for index, value in enumerate(values))


def test_episode_bootstrap_interval_is_deterministic_and_bounds_positive_edge():
    rows = observations([0.08 + (index % 5) * 0.002 for index in range(40)])
    kwargs = {"observations": rows, "support": {"s": frozenset({"LONG", "CASH"})},
              "minimum_independent_episodes": 20, "resamples": 500, "seed": 17,
              "minimum_lower_bound": 0.02}
    first = bootstrap_q_uncertainty(**kwargs)
    second = bootstrap_q_uncertainty(**kwargs)
    estimate = first.estimates[("s", "LONG")]
    assert first.report_sha256 == second.report_sha256
    assert estimate.independent_episode_count == 40
    assert estimate.lower_bound is not None and estimate.upper_bound is not None
    assert estimate.lower_bound <= estimate.mean_net_q <= estimate.upper_bound
    assert estimate.capital_eligible is True
    assert first.promotion_authorized is False
    assert verify_q_uncertainty_report(first)
    assert not verify_q_uncertainty_report(replace(first, report_sha256="0" * 64))


def test_lower_bound_and_reconciled_costs_control_capital_eligibility():
    low_edge = bootstrap_q_uncertainty(
        observations=observations([0.01 + (i % 4) * 0.001 for i in range(40)]),
        support={"s": frozenset({"LONG"})}, minimum_independent_episodes=20,
        resamples=300, seed=5, minimum_lower_bound=0.02,
    )
    assert low_edge.estimates[("s", "LONG")].capital_eligible is False
    no_costs = bootstrap_q_uncertainty(
        observations=observations([0.1 + (i % 3) * 0.001 for i in range(40)], costs=False),
        support={"s": frozenset({"LONG"})}, minimum_independent_episodes=20,
        resamples=300, seed=5, minimum_lower_bound=0.0,
    )
    estimate = no_costs.estimates[("s", "LONG")]
    assert estimate.lower_bound is not None and estimate.lower_bound > 0
    assert estimate.capital_eligible is False


def test_insufficient_episodes_has_no_interval_and_no_eligibility():
    result = bootstrap_q_uncertainty(
        observations=observations([0.2, 0.3, 0.4]), support={"s": frozenset({"LONG"})},
        minimum_independent_episodes=5, resamples=100, minimum_lower_bound=0.0,
    )
    estimate = result.estimates[("s", "LONG")]
    assert estimate.lower_bound is None and estimate.upper_bound is None
    assert estimate.capital_eligible is False


def test_unsupported_actions_and_invalid_inputs_fail_closed():
    with pytest.raises(QUncertaintyError, match="outside frozen support"):
        bootstrap_q_uncertainty(observations=observations([0.1, 0.2]),
                                support={"s": frozenset({"CASH"})}, resamples=100)
    with pytest.raises(QUncertaintyError, match="at least 100"):
        bootstrap_q_uncertainty(observations=observations([0.1, 0.2]),
                                support={"s": frozenset({"LONG"})}, resamples=10)
    with pytest.raises(QUncertaintyError, match="finite"):
        BootstrapQObservation("e", "s", "A", float("nan"), True, "a" * 64, 1)


def test_bootstrap_rejects_mixed_declared_horizons():
    rows = (
        BootstrapQObservation("e1", "s", "LONG", 0.1, True, "a" * 64, 1),
        BootstrapQObservation("e2", "s", "LONG", 0.2, True, "b" * 64, 2),
    )
    with pytest.raises(QUncertaintyError, match="same declared holding horizon"):
        bootstrap_q_uncertainty(observations=rows, support={"s": frozenset({"LONG"})})
