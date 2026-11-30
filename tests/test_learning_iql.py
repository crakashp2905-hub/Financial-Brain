from datetime import datetime, timezone

import pytest

from financial_brain.learning.iql import IQLError, IQLTransition, fit_tabular_iql
from financial_brain.learning.risk_limit_freeze import (
    RiskLimitConfiguration, start_risk_limit_training,
)


def toy_rows():
    return (
        IQLTransition("s0", "A", 1.0, "s1", False),
        IQLTransition("s0", "B", 0.0, "s1", False),
        IQLTransition("s1", "A", 2.0, None, True),
        IQLTransition("s1", "B", 0.0, None, True),
    )


def training_state(training_id="iql-test"):
    limits = RiskLimitConfiguration.create({"risk_budget": 1.0})
    return start_risk_limit_training(
        training_id=training_id, initial_limits=limits,
        started_at=datetime(2026, 11, 30, 9, tzinfo=timezone.utc),
    )


def test_iql_uses_dataset_actions_expectile_values_and_terminal_targets():
    report = fit_tabular_iql(toy_rows(), gamma=0.5, expectile=0.75, iterations=8,
                             risk_limit_training_state=training_state())
    assert report.q_values[("s1", "A")] == pytest.approx(2.0)
    assert report.q_values[("s1", "B")] == pytest.approx(0.0)
    assert report.state_values["s1"] == pytest.approx(1.5)
    assert report.q_values[("s0", "A")] == pytest.approx(1.75)
    assert report.q_values[("s0", "B")] == pytest.approx(0.75)
    assert set(report.policy_probabilities["s1"]) == {"A", "B"}
    assert report.policy_probabilities["s1"]["A"] > report.policy_probabilities["s1"]["B"]
    assert report.research_only is True
    assert report.promotion_authorized is False


def test_iql_is_deterministic_and_never_invents_actions():
    state = training_state()
    first = fit_tabular_iql(toy_rows(), gamma=0.9, iterations=4, risk_limit_training_state=state)
    second = fit_tabular_iql(tuple(reversed(toy_rows())), gamma=0.9, iterations=4,
                             risk_limit_training_state=state)
    assert first.report_sha256 == second.report_sha256
    assert set(first.q_values) == {(row.state, row.action) for row in toy_rows()}
    assert all(set(actions) <= {row.action for row in toy_rows() if row.state == state}
               for state, actions in first.policy_probabilities.items())
    assert all(sum(probabilities.values()) == pytest.approx(1.0)
               for probabilities in first.policy_probabilities.values())


@pytest.mark.parametrize("kwargs, message", [
    ({"gamma": 1.1}, "gamma"),
    ({"expectile": 1.0}, "expectile"),
    ({"temperature": 0.0}, "temperature"),
    ({"max_advantage_weight": 0.5}, "maximum advantage weight"),
    ({"iterations": 0}, "iterations"),
])
def test_iql_rejects_invalid_frozen_parameters(kwargs, message):
    with pytest.raises(IQLError, match=message):
        fit_tabular_iql(toy_rows(), risk_limit_training_state=training_state(), **kwargs)


def test_iql_rejects_invalid_transitions_and_nonfinite_targets():
    with pytest.raises(IQLError, match="cannot bootstrap"):
        IQLTransition("s", "A", 1.0, "s1", True)
    with pytest.raises(IQLError, match="next state"):
        IQLTransition("s", "A", 1.0, None, False)
    with pytest.raises(IQLError, match="numerical bound"):
        fit_tabular_iql((IQLTransition("s", "A", 1e308, None, True),), iterations=2,
                        risk_limit_training_state=training_state())


def test_iql_refuses_to_train_without_a_frozen_risk_limit_state():
    with pytest.raises(IQLError, match="risk-limit training state is mandatory"):
        fit_tabular_iql(toy_rows())


def test_iql_report_binds_verified_immutable_risk_limit_snapshot():
    limits = RiskLimitConfiguration.create({"max_daily_loss_inr": 2500, "max_gross_inr": 100000})
    state = start_risk_limit_training(
        training_id="iql-risk-bound", initial_limits=limits,
        started_at=datetime(2026, 11, 30, 9, tzinfo=timezone.utc),
    )
    first = fit_tabular_iql(toy_rows(), risk_limit_training_state=state, iterations=4)
    second = fit_tabular_iql(toy_rows(), risk_limit_training_state=state, iterations=4)
    assert first.risk_limit_state_sha256 is not None
    assert first.risk_limit_state_sha256 == second.risk_limit_state_sha256
    assert first.report_sha256 == second.report_sha256


def test_iql_fails_closed_on_tampered_risk_limit_snapshot():
    from dataclasses import replace

    from financial_brain.learning.risk_limit_freeze import RiskLimitTrainingState

    limits = RiskLimitConfiguration.create({"max_daily_loss_inr": 2500})
    state = start_risk_limit_training(
        training_id="iql-risk-tamper", initial_limits=limits,
        started_at=datetime(2026, 11, 30, 9, tzinfo=timezone.utc),
    )
    tampered = replace(state, initial_limits_sha256="f" * 64)
    assert isinstance(tampered, RiskLimitTrainingState)
    with pytest.raises(IQLError, match="risk-limit training state is not valid"):
        fit_tabular_iql(toy_rows(), risk_limit_training_state=tampered)
