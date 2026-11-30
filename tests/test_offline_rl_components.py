
import pytest

from financial_brain.learning.offline_rl_components import (
    ActionSupport, AdamConfig, AdamState, GradientBatch, OfflineRLComponentError,
    Policy, TargetValueFunction, ValueFunction, adam_step, seeded_parameters,
)


def test_value_target_and_support_are_separate_typed_components():
    value = ValueFunction({("s", "A"): 1.5})
    target = TargetValueFunction({("s", "A"): 1.0}, source_step=7)
    support = ActionSupport({"s": frozenset({"A", "CASH"})})
    assert value.value("s", "A") == 1.5
    assert target.values[("s", "A")] == 1.0
    assert target.source_step == 7
    assert support.mask("s", ("A", "B", "CASH")) == (True, False, True)
    with pytest.raises(OfflineRLComponentError, match="outside fitted"):
        value.value("s", "B")


def test_policy_cannot_assign_probability_outside_support():
    support = ActionSupport({"s": frozenset({"A", "CASH"})})
    policy = Policy({"s": {"A": 0.75, "CASH": 0.25}}, support)
    assert sum(policy.probabilities["s"].values()) == pytest.approx(1.0)
    with pytest.raises(OfflineRLComponentError, match="exactly its declared"):
        Policy({"s": {"A": 0.5, "CASH": 0.25, "UNSEEN": 0.25}}, support)


def test_seeded_parameter_initialization_is_stable_and_order_independent():
    keys = (("s1", "A"), ("s0", "CASH"))
    first = seeded_parameters(keys, seed=123)
    second = seeded_parameters(tuple(reversed(keys)), seed=123)
    third = seeded_parameters(keys, seed=124)
    assert first == second
    assert first != third


def test_adam_uses_typed_optimizer_state_and_expected_first_update():
    keys = {("s", "A"): 1.0}
    gradient = GradientBatch({("s", "A"): 2.0}, "a" * 64)
    params, state = adam_step(keys, gradient, state=AdamState({}, {}),
                              config=AdamConfig(learning_rate=0.1))
    assert params[("s", "A")] == pytest.approx(0.9)
    assert state.step == 1
    assert state.first_moment[("s", "A")] == pytest.approx(0.2)
    assert state.second_moment[("s", "A")] == pytest.approx(0.004)


def test_gradient_global_norm_is_clipped_and_shape_mismatch_fails():
    parameters = {("s", "A"): 0.0, ("s", "B"): 0.0}
    gradient = GradientBatch({("s", "A"): 3.0, ("s", "B"): 4.0}, "b" * 64)
    result, _ = adam_step(parameters, gradient, state=AdamState({}, {}),
                          config=AdamConfig(learning_rate=0.1, max_global_norm=1.0))
    assert result[("s", "A")] == pytest.approx(-0.1)
    assert result[("s", "B")] == pytest.approx(-0.1)
    with pytest.raises(OfflineRLComponentError, match="exactly match"):
        adam_step(parameters, GradientBatch({("s", "A"): 1.0}, "c" * 64),
                  state=AdamState({}, {}))


def test_component_types_reject_nonfinite_or_inconsistent_optimizer_data():
    with pytest.raises(OfflineRLComponentError, match="finite"):
        ValueFunction({("s", "A"): float("nan")})
    with pytest.raises(OfflineRLComponentError, match="second moments"):
        AdamState({("s", "A"): 0.0}, {("s", "A"): -1.0})
