from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.learning.behavior_logging import (
    BehaviorPolicyLoggingReceipt, probability_distribution_sha256,
)
from financial_brain.learning.sequential_ope import (
    LoggedTrajectoryStep, SequentialOPEConfig, SequentialOPEError,
    evaluate_sequential_policy,
)
from financial_brain.learning.trajectory import TransitionEvidence


NOW = datetime(2026, 11, 20, 9, 30, tzinfo=timezone.utc)


def config(**kwargs) -> SequentialOPEConfig:
    values = {"max_horizon": 3, "max_cumulative_weight": 10.0, "min_episodes": 2,
              "min_effective_sample_size": 2.0, "max_confidence_radius": 1000.0,
              "max_abs_reward": 1.0}
    values.update(kwargs)
    return SequentialOPEConfig(**values)


def step(episode: str, depth: int, reward: float, *, behavior=None, target=None,
         chosen="A", done=False, evidence=TransitionEvidence.HISTORICAL_REPLAY,
         decision_at=None, matured_at=None) -> LoggedTrajectoryStep:
    behavior = behavior or {"A": 0.5, "B": 0.5}
    target = target or {"A": 0.5, "B": 0.5}
    decided = decision_at or NOW + timedelta(minutes=depth)
    decision_id = f"{episode}-d{depth}"
    source_sha = ("a" if depth % 2 == 0 else "b") * 64
    receipt = BehaviorPolicyLoggingReceipt(
        decision_id, "fixture-behavior", "v1", decided, decided,
        probability_distribution_sha256(behavior), source_sha,
    )
    return LoggedTrajectoryStep(
        episode, decision_id, decided,
        matured_at or decided + timedelta(seconds=1), tuple(behavior), chosen,
        behavior, target, reward, evidence, source_sha, done, receipt,
    )


def test_sequential_estimators_and_empirical_bernstein_interval_are_reported() -> None:
    rows = tuple(row for episode, rewards in (("e1", (1.0, 0.0)), ("e2", (2.0, 0.0)),
                                               ("e3", (3.0, 0.0)))
                 for depth, reward in enumerate(rewards)
                 for row in (step(episode, depth, reward, done=depth == 1),))
    report = evaluate_sequential_policy(rows, variant_id="fixed-target",
                                        config=config(max_abs_reward=3.0))
    assert report["status"] == "OPE_ESTIMATE"
    assert report["estimators"]["trajectory_is"] == pytest.approx(2.0)
    assert report["estimators"]["per_decision_is"] == pytest.approx(2.0)
    assert report["estimators"]["per_decision_self_normalized_is"] == pytest.approx(2.0)
    assert report["confidence_interval"]["method"] == "EMPIRICAL_BERNSTEIN_EPISODE_LEVEL"
    assert report["confidence_interval"]["lower"] <= 2.0 <= report["confidence_interval"]["upper"]
    assert report["diagnostics"]["min_effective_sample_size"] == pytest.approx(3.0)
    assert report["research_only"] is True and report["promotion_authorized"] is False


def test_target_policy_without_behavior_support_abstains() -> None:
    rows = tuple(step(f"e{i}", 0, 0.1, behavior={"A": 1.0, "B": 0.0},
                      target={"A": 0.0, "B": 1.0}, done=True) for i in range(3))
    report = evaluate_sequential_policy(rows, variant_id="unsupported", config=config())
    assert report["status"] == "NO_VALID_OPE"
    assert report["reason"] == "TARGET_ACTION_OUTSIDE_BEHAVIOR_SUPPORT"
    assert report["estimators"] == {}


def test_cumulative_weight_explosion_abstains_instead_of_clipping() -> None:
    rows = tuple(row for i in range(3) for depth in range(2)
                 for row in (step(f"e{i}", depth, 0.1, behavior={"A": 0.1, "B": 0.9},
                                  target={"A": 1.0, "B": 0.0}, done=depth == 1),))
    report = evaluate_sequential_policy(rows, variant_id="large-ratio",
                                        config=config(max_cumulative_weight=5.0))
    assert report["status"] == "NO_VALID_OPE"
    assert report["reason"] == "CUMULATIVE_IMPORTANCE_WEIGHT_EXPLODED"


def test_effective_sample_size_and_uncertainty_gates_abstain() -> None:
    rows = tuple(step(f"e{i}", 0, 0.1, behavior={"A": 0.5, "B": 0.5},
                      target={"A": 0.0, "B": 1.0}, done=True) for i in range(4))
    no_support = evaluate_sequential_policy(rows, variant_id="ess", config=config())
    assert no_support["reason"] == "INSUFFICIENT_EFFECTIVE_SAMPLE_SIZE"
    high_bound_rows = tuple(step(f"h{i}", 0, float(i % 2), done=True) for i in range(20))
    wide = evaluate_sequential_policy(high_bound_rows, variant_id="wide",
                                      config=config(min_episodes=10, min_effective_sample_size=10,
                                                    max_confidence_radius=0.01))
    assert wide["status"] == "NO_VALID_OPE"
    assert wide["reason"] == "CONFIDENCE_RADIUS_EXCEEDS_FROZEN_LIMIT"


def test_episode_structure_and_causality_are_enforced() -> None:
    with pytest.raises(SequentialOPEError, match="terminal final transition"):
        evaluate_sequential_policy((step("e1", 0, 0.1, done=False),
                                    step("e2", 0, 0.1, done=True)),
                                   variant_id="bad", config=config())
    with pytest.raises(SequentialOPEError, match="cannot mature before"):
        step("early", 0, 0.1, done=True, matured_at=NOW - timedelta(seconds=1))
    with pytest.raises(SequentialOPEError, match="sum to one"):
        step("bad-prob", 0, 0.1, done=True, behavior={"A": 0.2, "B": 0.2})


def test_no_logged_steps_or_too_few_episodes_returns_no_estimate() -> None:
    assert evaluate_sequential_policy((), variant_id="empty")["reason"] == "NO_LOGGED_STEPS"
    rows = (step("only-one", 0, 0.1, done=True),)
    report = evaluate_sequential_policy(rows, variant_id="small", config=config())
    assert report["reason"] == "INSUFFICIENT_EPISODES"
