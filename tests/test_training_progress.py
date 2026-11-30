from __future__ import annotations

import pytest

from financial_brain.learning.training_progress import (
    OptimizationPoint,
    TrainingProgressError,
    record_optimization_progress,
)


def test_training_objective_improvement_is_explicitly_not_market_performance():
    receipt = record_optimization_progress(
        algorithm="tabular-iql", dataset_sha256="a" * 64, objective_name="bellman_loss",
        points=(OptimizationPoint(0, 1.0), OptimizationPoint(20, 0.25)),
    )
    assert receipt.optimization_improved
    assert receipt.interpretation == "OPTIMIZATION_PROGRESS_ONLY"
    assert not receipt.market_performance_claimed
    assert not receipt.promotion_authorized


def test_objective_direction_controls_only_optimization_comparison():
    receipt = record_optimization_progress(
        algorithm="learner", dataset_sha256="b" * 64, objective_name="training_reward",
        direction="MAXIMIZE", points=(OptimizationPoint(1, 0.1), OptimizationPoint(2, 0.8)),
    )
    assert receipt.optimization_improved
    assert receipt.interpretation == "OPTIMIZATION_PROGRESS_ONLY"
    assert not receipt.market_performance_claimed


@pytest.mark.parametrize("points", [
    (OptimizationPoint(0, 1.0),),
    (OptimizationPoint(1, 1.0), OptimizationPoint(1, 0.5)),
    (OptimizationPoint(0, float("nan")), OptimizationPoint(1, 0.5)),
])
def test_incomplete_or_invalid_optimization_trace_is_rejected(points):
    with pytest.raises(TrainingProgressError):
        record_optimization_progress(algorithm="learner", dataset_sha256="a" * 64,
                                     objective_name="loss", points=points)


def test_invalid_direction_and_dataset_identity_are_rejected():
    with pytest.raises(TrainingProgressError, match="direction"):
        record_optimization_progress(algorithm="learner", dataset_sha256="a" * 64,
            objective_name="loss", direction="PROFIT", points=(OptimizationPoint(0, 1), OptimizationPoint(1, 0)))
    with pytest.raises(TrainingProgressError, match="SHA-256"):
        record_optimization_progress(algorithm="learner", dataset_sha256="bad",
            objective_name="loss", points=(OptimizationPoint(0, 1), OptimizationPoint(1, 0)))
