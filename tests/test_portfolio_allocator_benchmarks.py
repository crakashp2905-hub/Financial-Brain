from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.portfolio.allocator_benchmarks import (
    AllocationBenchmarkError,
    AllocationEvaluationSession,
    AllocationMethod,
    FrozenAllocationPolicy,
    build_frozen_allocation_policy_suite,
    compare_allocation_methods,
)
from financial_brain.learning.risk_baselines import RiskBaselineConfig, RiskBaselineSnapshot

START = datetime(2026, 10, 1, 9, 15, tzinfo=timezone.utc)
TRAIN = "a" * 64
EVALUATION = "b" * 64


def _policies(*, frozen_at=START - timedelta(days=2), train_hash=TRAIN):
    pairs = (
        (AllocationMethod.EQUAL_RISK, {"A": 0.50, "B": 0.50}),
        (AllocationMethod.EQUAL_WEIGHT, {"A": 0.50, "B": 0.50}),
        (AllocationMethod.VOLATILITY_TARGETED, {"A": 0.70, "B": 0.20}),
        (AllocationMethod.ROBUST_MEAN_VARIANCE, {"A": 0.65, "B": 0.25}),
        (AllocationMethod.REINFORCEMENT_LEARNING, {"A": 0.30, "B": 0.60}),
    )
    return tuple(FrozenAllocationPolicy(method, "v1", frozen_at, frozen_at,
                                        train_hash, f"{index + 1:x}" * 64, weights)
                 for index, (method, weights) in enumerate(pairs))


def _sessions():
    return (
        AllocationEvaluationSession("s1", START, {"A": 0.02, "B": -0.01}, 0.001),
        AllocationEvaluationSession("s2", START + timedelta(days=1), {"A": -0.03, "B": 0.04}, 0.001),
        AllocationEvaluationSession("s3", START + timedelta(days=2), {"A": 0.01, "B": 0.01}, 0.001),
    )


def test_all_methods_are_frozen_and_scored_on_the_same_net_session_panel():
    result = compare_allocation_methods(policies=_policies(), sessions=_sessions(),
                                       evaluation_data_sha256=EVALUATION)
    assert set(result.method_metrics) == {method.value for method in AllocationMethod}
    assert result.evaluation_sessions == 3
    assert result.method_metrics["EQUAL_WEIGHT"]["cash_weight"] == 0.0
    assert result.method_metrics["VOLATILITY_TARGETED"]["cash_weight"] == pytest.approx(0.1)
    assert all(metric["session_return_sha256"] for metric in result.method_metrics.values())
    assert not result.promotion_allowed
    assert result == compare_allocation_methods(policies=_policies(), sessions=_sessions(),
                                                evaluation_data_sha256=EVALUATION)


def test_missing_method_or_mismatched_training_snapshot_is_refused():
    with pytest.raises(AllocationBenchmarkError, match="all five methods"):
        compare_allocation_methods(policies=_policies()[:-1], sessions=_sessions(),
                                   evaluation_data_sha256=EVALUATION)
    policies = list(_policies())
    policies[-1] = FrozenAllocationPolicy(AllocationMethod.REINFORCEMENT_LEARNING, "v1",
                                          START - timedelta(days=2), START - timedelta(days=2),
                                          "c" * 64, "e" * 64, {"A": 0.3, "B": 0.6})
    with pytest.raises(AllocationBenchmarkError, match="same training-data"):
        compare_allocation_methods(policies=tuple(policies), sessions=_sessions(),
                                   evaluation_data_sha256=EVALUATION)


def test_no_policy_can_be_frozen_after_evaluation_starts_or_exceed_capital():
    with pytest.raises(AllocationBenchmarkError, match="frozen before"):
        compare_allocation_methods(policies=_policies(frozen_at=START), sessions=_sessions(),
                                   evaluation_data_sha256=EVALUATION)
    with pytest.raises(AllocationBenchmarkError, match="cannot exceed full capital"):
        FrozenAllocationPolicy(AllocationMethod.EQUAL_WEIGHT, "v1", START - timedelta(days=2),
                              START - timedelta(days=2), TRAIN, "f" * 64, {"A": 0.8, "B": 0.4})


def test_builder_generates_four_baselines_and_binds_frozen_rl_on_same_snapshot():
    snapshot = RiskBaselineSnapshot(
        as_of_id="train-cutoff", dataset_sha256=TRAIN, cost_model_sha256="c" * 64,
        asset_ids=("A", "B", "C"), momentum=(0.10, 0.06, 0.02),
        expected_returns=(0.09, 0.07, 0.04), return_uncertainty=(0.01, 0.01, 0.02),
        volatility=(0.20, 0.10, 0.15), transaction_costs=(0.005, 0.005, 0.005),
        covariance=((0.04, 0.005, 0.004), (0.005, 0.01, 0.003), (0.004, 0.003, 0.0225)),
    )
    config = RiskBaselineConfig(maximum_invested_fraction=0.6, maximum_name_fraction=0.5)
    kwargs = dict(
        frozen_at=START - timedelta(days=1), training_window_end=START - timedelta(days=2),
        policy_version="allocator-v1", reinforcement_learning_weights={
            "A": 0.2, "B": 0.2, "C": 0.2,
        }, reinforcement_learning_parameters_sha256="d" * 64, config=config,
    )
    policies = build_frozen_allocation_policy_suite(snapshot, **kwargs)
    assert {row.method for row in policies} == set(AllocationMethod)
    assert all(row.training_data_sha256 == TRAIN for row in policies)
    assert all(sum(row.weights.values()) <= config.maximum_invested_fraction + 1e-9
               for row in policies)
    assert policies == build_frozen_allocation_policy_suite(snapshot, **kwargs)
    sessions = (
        AllocationEvaluationSession("c1", START, {"A": 0.02, "B": 0.01, "C": -0.01}, 0.001),
        AllocationEvaluationSession("c2", START + timedelta(days=1),
                                    {"A": -0.01, "B": 0.03, "C": 0.02}, 0.001),
    )
    result = compare_allocation_methods(
        policies=policies, sessions=sessions, evaluation_data_sha256=EVALUATION)
    assert result.evaluation_sessions == len(sessions)
    assert not result.promotion_allowed


def test_builder_refuses_rl_weights_outside_frozen_universe_or_capital_budget():
    snapshot = RiskBaselineSnapshot(
        as_of_id="train-cutoff", dataset_sha256=TRAIN, cost_model_sha256="c" * 64,
        asset_ids=("A", "B"), momentum=(0.1, 0.1), expected_returns=(0.1, 0.1),
        return_uncertainty=(0.01, 0.01), volatility=(0.2, 0.2),
        transaction_costs=(0.01, 0.01), covariance=((0.04, 0.0), (0.0, 0.04)),
    )
    base = dict(frozen_at=START - timedelta(days=1),
                training_window_end=START - timedelta(days=2), policy_version="v1",
                reinforcement_learning_parameters_sha256="d" * 64)
    with pytest.raises(AllocationBenchmarkError, match="candidate set"):
        build_frozen_allocation_policy_suite(snapshot, reinforcement_learning_weights={"A": 0.3}, **base)
    with pytest.raises(AllocationBenchmarkError, match="per-name cap"):
        build_frozen_allocation_policy_suite(
            snapshot, reinforcement_learning_weights={"A": 0.6, "B": 0.2}, **base)
