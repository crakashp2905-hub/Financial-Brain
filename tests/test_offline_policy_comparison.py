from datetime import datetime, timedelta, timezone
from dataclasses import replace

import pytest

from financial_brain.learning.offline_policy_comparison import (
    MatchedPolicyDecision,
    OfflinePolicyComparisonError,
    compare_offline_policy_actions,
)


START = datetime(2026, 10, 1, 9, 15, tzinfo=timezone.utc)
FROZEN = START - timedelta(days=1)


def decisions():
    rows = []
    actions = [
        ("LONG", "LONG", "LONG"),
        ("SHORT", "LONG", "SHORT"),
        ("CASH", "CASH", "CASH"),
        ("LONG", "LONG", "CASH"),
    ]
    for index, (learned, cloned, legacy) in enumerate(actions):
        decided = START + timedelta(minutes=index)
        rows.append(MatchedPolicyDecision(
            index + 1, f"decision-{index}", "heldout-episode", decided,
            f"{index + 1:064x}", ("CASH", "LONG", "SHORT"),
            learned, cloned, legacy,
        ))
    return tuple(rows)


def compare(rows=None, *, frozen=FROZEN):
    return compare_offline_policy_actions(
        rows or decisions(), learned_policy_sha256="a" * 64,
        cloned_policy_sha256="b" * 64, legacy_policy_sha256="c" * 64,
        policies_frozen_at=frozen,
    )


def test_three_policies_are_compared_on_identical_states_without_claiming_returns():
    first = compare()
    assert first.decision_count == 4
    assert first.unique_episode_count == 1
    assert first.pairwise_action_agreement == {
        "learned_vs_cloned": 0.75,
        "learned_vs_legacy": 0.75,
        "cloned_vs_legacy": 0.5,
    }
    assert first.learned_vs_legacy_divergence_count == 1
    assert first.policy_switch_rate["learned"] == pytest.approx(1.0)
    assert first.economic_performance == "NOT_ESTIMATED_ACTION_COMPARISON_ONLY"
    assert first.simulator_rollout_included is False
    assert compare().result_sha256 == first.result_sha256


def test_actions_must_be_feasible_for_the_matched_state_and_policies_frozen():
    with pytest.raises(OfflinePolicyComparisonError, match="every policy action must be feasible"):
        replace(decisions()[0], eligible_actions=("CASH", "SHORT"))
    with pytest.raises(OfflinePolicyComparisonError, match="frozen before evaluation"):
        compare(frozen=START + timedelta(seconds=1))


def test_missing_sequence_duplicate_decision_and_policy_identity_are_rejected():
    rows = decisions()
    gap = (rows[0], *rows[2:])
    with pytest.raises(OfflinePolicyComparisonError, match="omit observations"):
        compare(gap)
    duplicate = (rows[0], replace(rows[1], decision_id=rows[0].decision_id), *rows[2:])
    with pytest.raises(OfflinePolicyComparisonError, match="unique"):
        compare(duplicate)
    with pytest.raises(OfflinePolicyComparisonError, match="distinct frozen identities"):
        compare_offline_policy_actions(
            rows, learned_policy_sha256="a" * 64, cloned_policy_sha256="a" * 64,
            legacy_policy_sha256="c" * 64, policies_frozen_at=FROZEN,
        )

