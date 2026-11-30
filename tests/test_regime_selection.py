import pytest

from financial_brain.learning.contextual_selection import (
    ActionFeatures,
    LinearSelectionConfig,
    LoggedReward,
)
from financial_brain.learning.regime_selection import (
    ArmProofState,
    RegimeSelectionError,
    select_regime_aware,
)


def actions():
    return (ActionFeatures("CASH", (1.0,)), ActionFeatures("H005", (1.0,)),
            ActionFeatures("H003", (1.0,)))


def test_regime_change_does_not_transfer_old_regime_rewards_to_untested_arms():
    result = select_regime_aware(
        decision_id="new-regime", regime_id="RANGE", previous_regime_id="TREND",
        actions=actions(),
        history=(LoggedReward("H005", (1.0,), 500.0, regime_id="TREND"),
                 LoggedReward("H003", (1.0,), 400.0, regime_id="TREND")),
        config=LinearSelectionConfig(), minimum_matured_observations_per_arm=1,
    )
    assert result.regime_changed is True
    assert result.selected_action == "CASH"
    assert result.reason_code == "REGIME_CHANGE_COLD_START"
    assert result.arm_states["H005"] is ArmProofState.UNPROVEN
    assert result.arm_states["H003"] is ArmProofState.UNPROVEN
    assert dict(result.behavior_probabilities) == {"CASH": 1.0, "H005": 0.0, "H003": 0.0}


def test_arm_requires_minimum_mature_observations_in_current_regime():
    history = (
        LoggedReward("H005", (1.0,), 10.0, regime_id="TREND"),
        LoggedReward("H005", (1.0,), 12.0, regime_id="TREND"),
        LoggedReward("H003", (1.0,), 99.0, regime_id="TREND"),
        LoggedReward("H005", (1.0,), 100.0, regime_id="RANGE"),
    )
    result = select_regime_aware(
        decision_id="partial-proof", regime_id="RANGE", previous_regime_id="RANGE",
        actions=actions(), history=history,
        config=LinearSelectionConfig(confidence_scale=0, max_action_probability=0.8),
        minimum_matured_observations_per_arm=2,
    )
    assert result.regime_changed is False
    assert result.support_counts == {"CASH": 0, "H005": 1, "H003": 0}
    assert result.arm_states["H005"] is ArmProofState.UNPROVEN
    assert result.arm_states["H003"] is ArmProofState.UNPROVEN
    assert result.selected_action == "CASH"
    assert result.reason_code == "NO_PROVEN_ARM_FOR_REGIME"


def test_proven_current_regime_arm_can_compete_but_unproven_arm_has_zero_probability():
    history = (LoggedReward("H005", (1.0,), 10.0, regime_id="RANGE"),) * 2
    result = select_regime_aware(
        decision_id="proven-one", regime_id="RANGE", previous_regime_id=None,
        actions=actions(), history=history,
        config=LinearSelectionConfig(confidence_scale=0, max_action_probability=0.8),
        minimum_matured_observations_per_arm=2,
    )
    assert result.arm_states["H005"] is ArmProofState.PROVEN
    assert result.arm_states["H003"] is ArmProofState.UNPROVEN
    assert result.behavior_probabilities["H003"] == 0.0
    assert sum(result.behavior_probabilities.values()) == pytest.approx(1.0)


def test_regime_selection_requires_a_positive_maturity_threshold():
    with pytest.raises(RegimeSelectionError, match="positive integer"):
        select_regime_aware(
            decision_id="bad", regime_id="TREND", previous_regime_id=None,
            actions=actions(), history=(), config=LinearSelectionConfig(),
            minimum_matured_observations_per_arm=0,
        )
