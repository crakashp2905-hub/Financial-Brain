import pytest

from financial_brain.learning.contextual_selection import (
    ActionFeatures, ContextualSelectionError, LinearSelectionConfig, LoggedReward,
    select_linear_thompson, select_linear_ucb, select_with_confidence_abstention,
)


def fixture_data():
    actions = (
        ActionFeatures("CASH", (0.0, 0.0)),
        ActionFeatures("H005", (1.0, 0.0)),
        ActionFeatures("H003", (0.0, 1.0)),
    )
    history = (LoggedReward("H005", (1.0, 0.0), 10.0),) * 8
    return actions, history


def test_linear_ucb_reports_arm_uncertainty_and_respects_probability_cap():
    actions, history = fixture_data()
    config = LinearSelectionConfig(max_action_probability=0.6, seed="frozen")
    result = select_linear_ucb(
        decision_id="d1", actions=actions, history=history, config=config,
    )
    assert result.algorithm == "LINEAR_UCB"
    assert result.estimated_mean_bps["H005"] == pytest.approx(80 / 9)
    assert result.uncertainty_bps["H003"] > result.uncertainty_bps["H005"]
    assert max(result.behavior_probabilities.values()) <= 0.6
    assert sum(result.behavior_probabilities.values()) == pytest.approx(1.0)
    assert result.physical_execution_authorized is False


def test_thompson_selector_is_seeded_and_returns_uncertainty_receipts():
    actions, history = fixture_data()
    config = LinearSelectionConfig(seed="thompson-v1")
    one = select_linear_thompson(
        decision_id="d2", actions=actions, history=history, config=config,
    )
    two = select_linear_thompson(
        decision_id="d2", actions=actions, history=history, config=config,
    )
    assert one == two
    assert one.algorithm == "LINEAR_THOMPSON"
    assert one.selected_action in {"CASH", "H005", "H003"}
    assert len(one.decision_sha256) == 64
    assert max(one.behavior_probabilities.values()) <= config.max_action_probability


def test_linear_selector_keeps_cash_and_handles_cash_only_without_forced_trade():
    cash = (ActionFeatures("CASH", (0.0,)),)
    result = select_linear_ucb(
        decision_id="cash-only", actions=cash, history=(),
        config=LinearSelectionConfig(),
    )
    assert result.selected_action == "CASH"
    assert dict(result.behavior_probabilities) == {"CASH": 1.0}


def test_linear_selector_rejects_missing_cash_unknown_history_and_impossible_cap():
    config = LinearSelectionConfig(max_action_probability=0.6)
    with pytest.raises(ContextualSelectionError, match="retain CASH"):
        select_linear_ucb(decision_id="x", actions=(ActionFeatures("H005", (1.0,)),),
                          history=(), config=config)
    with pytest.raises(ContextualSelectionError, match="candidate actions"):
        select_linear_ucb(
            decision_id="x", actions=(ActionFeatures("CASH", (0.0,)),),
            history=(LoggedReward("H005", (1.0,), 1.0),), config=config,
        )
    with pytest.raises(ContextualSelectionError, match="uniform minimum"):
        select_linear_ucb(
            decision_id="x", actions=(ActionFeatures("CASH", (0.0,)),
                                        ActionFeatures("H005", (1.0,)),
                                        ActionFeatures("H003", (0.5,))),
            history=(), config=LinearSelectionConfig(max_action_probability=0.2),
        )


def test_overlapping_top_arm_intervals_abstain_to_cash_with_reason():
    actions = (ActionFeatures("CASH", (1.0,)), ActionFeatures("H005", (1.0,)),
               ActionFeatures("H003", (1.0,)))
    history = (LoggedReward("H005", (1.0,), 100.0),
               LoggedReward("H003", (1.0,), 99.0))
    result = select_with_confidence_abstention(
        decision_id="overlap", actions=actions, history=history,
        config=LinearSelectionConfig(regularization=1, reward_noise_bps=1,
                                     confidence_scale=1, max_action_probability=0.8),
    )
    assert result.confidence_abstained is True
    assert result.selected_action == "CASH"
    assert result.abstention_reason == "TOP_ARM_CONFIDENCE_INTERVALS_OVERLAP"
    assert result.action_intervals_bps["H005"][0] <= result.action_intervals_bps["H003"][1]
    assert dict(result.behavior_probabilities) == {"CASH": 1.0, "H005": 0.0, "H003": 0.0}
    assert result.physical_execution_authorized is False


def test_separated_positive_interval_keeps_frozen_selector_result():
    actions = (ActionFeatures("CASH", (1.0,)), ActionFeatures("H005", (1.0,)),
               ActionFeatures("H003", (1.0,)))
    history = (LoggedReward("H005", (1.0,), 100.0), LoggedReward("H003", (1.0,), 0.0))
    result = select_with_confidence_abstention(
        decision_id="separated", actions=actions, history=history,
        config=LinearSelectionConfig(regularization=1, reward_noise_bps=1,
                                     confidence_scale=1, max_action_probability=0.8),
    )
    assert result.confidence_abstained is False
    assert result.abstention_reason is None
    assert result.action_intervals_bps["H005"][0] > result.action_intervals_bps["H003"][1]


def test_wide_uncertainty_overlaps_cash_and_abstains():
    actions = (ActionFeatures("CASH", (1.0,)), ActionFeatures("H005", (1.0,)))
    result = select_with_confidence_abstention(
        decision_id="cold", actions=actions, history=(),
        config=LinearSelectionConfig(),
    )
    assert result.confidence_abstained is True
    assert result.abstention_reason == "TOP_ARM_OVERLAPS_CASH_CONFIDENCE"
    assert result.selected_action == "CASH"
