from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.learning.offline_algorithm_panel import (
    REQUIRED_ALGORITHMS,
    OfflineAlgorithmPanelError,
    PolicyPanelDecision,
    compare_offline_algorithm_panel,
)


START = datetime(2026, 11, 30, 9, 15, tzinfo=timezone.utc)
FROZEN = START - timedelta(days=1)
HASHES = {name: f"{index + 1:064x}" for index, name in enumerate(REQUIRED_ALGORITHMS)}


def decisions():
    rows = []
    action_rows = (
        {"CQL": "CASH", "IQL": "CASH", "BC": "CASH", "FQI": "CASH",
         "CONTEXTUAL_BANDIT": "CASH", "DETERMINISTIC": "CASH"},
        {"CQL": "LONG", "IQL": "LONG", "BC": "CASH", "FQI": "LONG",
         "CONTEXTUAL_BANDIT": "LONG", "DETERMINISTIC": "CASH"},
        {name: "CASH" for name in REQUIRED_ALGORITHMS},
    )
    for index, actions in enumerate(action_rows):
        rows.append(PolicyPanelDecision(
            index + 1, f"decision-{index}", "episode-1", START + timedelta(minutes=index),
            f"{index + 101:064x}", ("CASH", "LONG"), actions,
        ))
    return tuple(rows)


def compare(rows=None):
    return compare_offline_algorithm_panel(rows or decisions(), policy_hashes=HASHES,
                                           policies_frozen_at=FROZEN)


def test_six_algorithms_share_identical_frozen_states_and_support():
    result = compare()
    assert result.decision_count == 3
    assert result.episode_count == 1
    assert result.pairwise_action_agreement["CQL_vs_IQL"] == pytest.approx(1.0)
    assert result.pairwise_action_agreement["CQL_vs_BC"] == pytest.approx(2 / 3)
    assert result.switch_rate["CQL"] == pytest.approx(2 / 2)
    assert result.economic_performance == "NOT_ESTIMATED_ACTION_PANEL_ONLY"
    assert result.promotion_authorized is False
    assert result.result_sha256 == compare().result_sha256


def test_missing_algorithm_policy_or_unfrozen_identity_fails_closed():
    with pytest.raises(OfflineAlgorithmPanelError, match="exact required"):
        compare_offline_algorithm_panel(decisions(), policy_hashes={"CQL": "a" * 64},
                                      policies_frozen_at=FROZEN)
    with pytest.raises(OfflineAlgorithmPanelError, match="frozen before"):
        compare_offline_algorithm_panel(decisions(), policy_hashes=HASHES,
                                        policies_frozen_at=START + timedelta(seconds=1))


def test_infeasible_action_duplicate_sample_and_sequence_gap_rejected():
    row = decisions()[0]
    with pytest.raises(OfflineAlgorithmPanelError, match="must be feasible"):
        PolicyPanelDecision(row.sequence, row.decision_id, row.episode_id, row.decided_at,
                            row.state_sha256, row.feasible_actions,
                            {**row.actions_by_policy, "CQL": "SHORT"})
    duplicate = (row, PolicyPanelDecision(2, row.decision_id, row.episode_id,
                                          START + timedelta(minutes=1), "b" * 64,
                                          row.feasible_actions, row.actions_by_policy))
    with pytest.raises(OfflineAlgorithmPanelError, match="unique"):
        compare(duplicate)
    with pytest.raises(OfflineAlgorithmPanelError, match="omit observations"):
        compare((decisions()[0], decisions()[2]))

