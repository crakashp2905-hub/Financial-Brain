import pytest

from financial_brain.learning.bandit_arms import ArmEligibility, BanditArmRegistry, CORE_ARM_IDS
from financial_brain.learning.bandit_policies import (
    BanditPolicyError, BanditRunMode, epsilon_greedy_decision,
)


def arms(*eligible):
    core = tuple(ArmEligibility(
        arm_id, arm_id == "CASH" or arm_id in eligible,
        "CASH_ALWAYS_AVAILABLE" if arm_id == "CASH" else
        "ELIGIBLE" if arm_id in eligible else "NOT_ELIGIBLE",
        None if arm_id == "CASH" else "a" * 64 if arm_id in eligible else None,
    ) for arm_id in CORE_ARM_IDS)
    return BanditArmRegistry(core)


def test_offline_epsilon_greedy_is_seeded_and_logs_action_probabilities():
    registry = arms("H003", "P3")
    first = epsilon_greedy_decision(
        decision_id="decision-1", registry=registry,
        score_bps={"CASH": 0.0, "H003": 5.0, "P3": 2.0},
        epsilon=0.2, seed="frozen-seed", mode=BanditRunMode.OFFLINE_BENCHMARK,
    )
    repeat = epsilon_greedy_decision(
        decision_id="decision-1", registry=registry,
        score_bps={"CASH": 0.0, "H003": 5.0, "P3": 2.0},
        epsilon=0.2, seed="frozen-seed", mode=BanditRunMode.OFFLINE_BENCHMARK,
    )
    assert first == repeat
    assert first.selected_arm in {"CASH", "H003", "P3"}
    assert first.observation_candidate_arm is None
    assert sum(first.behavior_probabilities.values()) == pytest.approx(1.0)
    assert first.behavior_probabilities["H003"] == pytest.approx(0.2 / 3 + 0.8)
    assert first.physical_execution_authorized is False


def test_shadow_epsilon_greedy_only_emits_non_cash_observation_candidate():
    result = epsilon_greedy_decision(
        decision_id="shadow-1", registry=arms("H003", "P3"),
        score_bps={"H003": 1.0, "P3": 3.0}, epsilon=0.5, seed="shadow-seed",
        mode=BanditRunMode.SHADOW_OBSERVATION,
    )
    assert result.selected_arm is None
    assert result.observation_candidate_arm in {"H003", "P3"}
    assert "CASH" not in result.behavior_probabilities
    assert result.observation_only is True
    assert result.physical_execution_authorized is False


def test_shadow_without_eligible_trading_arms_stays_cash_and_never_forces_trade():
    result = epsilon_greedy_decision(
        decision_id="cash-only", registry=arms(), score_bps={"CASH": -2.0},
        epsilon=1.0, seed="seed", mode=BanditRunMode.SHADOW_OBSERVATION,
    )
    assert result.selected_arm is None
    assert result.observation_candidate_arm is None
    assert dict(result.behavior_probabilities) == {"CASH": 1.0}


def test_epsilon_policy_rejects_unknown_arms_and_invalid_exploration_rate():
    with pytest.raises(BanditPolicyError, match="ineligible"):
        epsilon_greedy_decision(
            decision_id="invalid", registry=arms(), score_bps={"H005": 2.0},
            epsilon=0.1, seed="seed", mode=BanditRunMode.OFFLINE_BENCHMARK,
        )
    with pytest.raises(BanditPolicyError, match="epsilon"):
        epsilon_greedy_decision(
            decision_id="invalid", registry=arms(), score_bps={"CASH": 0.0},
            epsilon=1.1, seed="seed", mode=BanditRunMode.OFFLINE_BENCHMARK,
        )
