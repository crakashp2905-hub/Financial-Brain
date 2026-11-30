from datetime import date, datetime, timedelta, timezone
from dataclasses import replace
import hashlib
import json

import pytest

from financial_brain.learning.chronological_replay import (
    ChronologicalReplayError,
    build_chronological_replay,
)
from financial_brain.learning.trajectory import (
    EpisodeKey, PropensityStatus, RewardHorizonSpec, RewardHorizonUnit,
    Transition, TransitionEvidence, TransitionRewardEligibility,
)


START = datetime(2026, 10, 1, 9, 15, tzinfo=timezone.utc)


def episode_rows(name, start_index, count):
    rows = []
    key = EpisodeKey("replay-v1", "NSE:INFY", f"session-{name}", "strategy-v1",
                     "behavior-v1", "paper-account", f"episode-{name}")
    for offset in range(count):
        index = start_index + offset
        decided = START + timedelta(minutes=index)
        rows.append(Transition(
            key, f"{name}-d{offset}", decided, decided, decided + timedelta(seconds=1),
            {"price_bin": offset}, ("CASH", "HOLD"), "HOLD",
            PropensityStatus.UNAVAILABLE, None, "RESOLVED", None, float(offset),
            {"price_bin": offset + 1}, decided + timedelta(seconds=10),
            False, TransitionEvidence.LOCAL_PAPER,
            "a" * 64, f"{index + 1:064x}",
            reward_horizon=RewardHorizonSpec("session-close", RewardHorizonUnit.EXCHANGE_SESSION,
                                             1, 1, "SESSION_CLOSE"),
            reward_elapsed_units=1, reward_resolution_event="SESSION_CLOSE",
            reward_matured_at=decided + timedelta(seconds=10),
        ))
    return tuple(rows)


def receipt(row, *, eligible=True):
    blockers = [] if eligible else ["DATA_RIGHTS_MISSING"]
    payload = json.dumps({
        "decision_id": row.decision_id, "transition_sha256": row.row_sha256,
        "eligible": eligible, "blockers": blockers, "observed_quote_coverage": 1.0,
        "quote_evidence_sha256": "f" * 64,
    }, sort_keys=True, separators=(",", ":")).encode()
    return TransitionRewardEligibility(row.decision_id, row.row_sha256, eligible, tuple(blockers), 1.0,
                                       "f" * 64, payload, hashlib.sha256(payload).hexdigest())


def build(rows, **changes):
    return build_chronological_replay(
        rows, reward_eligibility=tuple(receipt(row) for row in rows),
        dataset_as_of=date(2026, 10, 2), window_size=3, **changes,
    )


def test_replay_windows_are_contiguous_chronological_and_never_cross_episodes():
    rows = (*episode_rows("A", 0, 5), *episode_rows("B", 10, 4))
    replay = build(rows)
    assert replay.window_size == 3
    assert replay.stride == 1
    assert replay.shuffle_applied is False
    assert replay.episode_count == 2
    assert replay.source_transition_count == 9
    assert len(replay.windows) == 5
    for window in replay.windows:
        assert len(window.transitions) == 3
        assert len({row.episode.episode_id for row in window.transitions}) == 1
        assert all(left.action_decision_ts < right.action_decision_ts
                   for left, right in zip(window.transitions, window.transitions[1:]))
        assert window.transitions[0].next_state == window.transitions[1].state


def test_replay_is_deterministic_under_source_order_but_never_shuffles_windows():
    rows = (*episode_rows("A", 0, 5), *episode_rows("B", 10, 4))
    first = build(rows)
    second = build(tuple(reversed(rows)))
    assert first.replay_sha256 == second.replay_sha256
    assert [window.window_sha256 for window in first.windows] == [
        window.window_sha256 for window in second.windows
    ]
    assert first.windows[0].transitions[0].action_decision_ts <= first.windows[-1].transitions[0].action_decision_ts


def test_broken_state_links_terminal_continuation_and_rights_fail_closed():
    rows = list(episode_rows("A", 0, 5))
    rows[2] = Transition(
        rows[2].episode, rows[2].decision_id, rows[2].action_decision_ts,
        rows[2].state_available_at, rows[2].first_eligible_fill_ts,
        {"price_bin": 999}, rows[2].eligible_actions, rows[2].chosen_action,
        rows[2].propensity_status, rows[2].action_probability, rows[2].outcome_status,
        rows[2].fill, rows[2].reward, rows[2].next_state, rows[2].next_state_available_at,
        rows[2].done, rows[2].evidence, rows[2].provenance_sha256,
        rows[2].source_event_sha256, reward_horizon=rows[2].reward_horizon,
        reward_elapsed_units=rows[2].reward_elapsed_units,
        reward_resolution_event=rows[2].reward_resolution_event,
        reward_matured_at=rows[2].reward_matured_at,
    )
    with pytest.raises(ChronologicalReplayError, match="state.*contiguous"):
        build(tuple(rows))
    valid = episode_rows("A", 0, 5)
    terminal_first = replace(valid[0], done=True, row_sha256="")
    with pytest.raises(ChronologicalReplayError, match="terminal transitions"):
        build((terminal_first, *valid[1:]))
    denied = (receipt(valid[0], eligible=False), *tuple(receipt(row) for row in valid[1:]))
    with pytest.raises(ChronologicalReplayError, match="eligible rights/quote"):
        build_chronological_replay(valid, reward_eligibility=denied,
                                   dataset_as_of=date(2026, 10, 2), window_size=3)


def test_invalid_window_parameters_and_short_episodes_are_rejected():
    rows = episode_rows("short", 0, 2)
    with pytest.raises(ChronologicalReplayError, match="no episode"):
        build(rows)
    with pytest.raises(ChronologicalReplayError, match="window size"):
        build_chronological_replay(rows, reward_eligibility=tuple(receipt(row) for row in rows),
                                   dataset_as_of=date(2026, 10, 2), window_size=1)

