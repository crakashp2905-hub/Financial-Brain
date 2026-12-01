"""Chronological contiguous replay windows for immutable offline-RL trajectories."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date

from .trajectory import EpisodeKey, Transition, TransitionEvidence, TransitionRewardEligibility


class ChronologicalReplayError(ValueError):
    """Replay construction would shuffle, mix, or leak unsupported trajectory rows."""


@dataclass(frozen=True, slots=True)
class ReplayWindow:
    episode: EpisodeKey
    ordinal: int
    transitions: tuple[Transition, ...]
    first_decision_at: str
    last_decision_at: str
    window_sha256: str


@dataclass(frozen=True, slots=True)
class ChronologicalReplay:
    window_size: int
    stride: int
    windows: tuple[ReplayWindow, ...]
    episode_count: int
    source_transition_count: int
    source_manifest_sha256: str
    replay_sha256: str
    shuffle_applied: bool = False


def build_chronological_replay(
    transitions: tuple[Transition, ...], *,
    reward_eligibility: tuple[TransitionRewardEligibility, ...],
    dataset_as_of: date, window_size: int, stride: int = 1,
) -> ChronologicalReplay:
    """Build ordered, overlapping contiguous windows without cross-episode mixing."""
    if not isinstance(transitions, tuple) or not transitions or any(
        not isinstance(row, Transition) for row in transitions
    ):
        raise ChronologicalReplayError("typed nonempty trajectory rows are required")
    if (not isinstance(reward_eligibility, tuple) or any(
        not isinstance(row, TransitionRewardEligibility) for row in reward_eligibility
    )):
        raise ChronologicalReplayError("typed eligibility receipts are required")
    if not isinstance(dataset_as_of, date):
        raise ChronologicalReplayError("frozen dataset as-of date is required")
    if type(window_size) is not int or window_size < 2 or type(stride) is not int or stride < 1:
        raise ChronologicalReplayError("window size must be >=2 and stride positive")
    if len({row.decision_id for row in transitions}) != len(transitions):
        raise ChronologicalReplayError("decision IDs must be unique")
    receipts = {row.decision_id: row for row in reward_eligibility}
    if len(receipts) != len(reward_eligibility) or set(receipts) != {
        row.decision_id for row in transitions
    }:
        raise ChronologicalReplayError("every replay row needs exactly one eligibility receipt")
    grouped: dict[EpisodeKey, list[Transition]] = {}
    for row in transitions:
        receipt = receipts[row.decision_id]
        if receipt.transition_sha256 != row.row_sha256 or not receipt.eligible:
            raise ChronologicalReplayError("replay row lacks matching eligible rights/quote evidence")
        if row.reward is None or row.reward_matured_at is None or row.reward_matured_at.date() > dataset_as_of:
            raise ChronologicalReplayError("replay row reward must be resolved by dataset cutoff")
        if row.evidence in {TransitionEvidence.SYNTHETIC_STRESS,
                            TransitionEvidence.DETERMINISTIC_FIXTURE}:
            raise ChronologicalReplayError("synthetic/fixture evidence cannot enter market replay")
        grouped.setdefault(row.episode, []).append(row)

    windows: list[ReplayWindow] = []
    for episode in sorted(grouped, key=lambda key: (
        key.dataset_version, key.instrument_id, key.session_id, key.strategy_id,
        key.behavior_policy_version, key.account_id, key.episode_id,
    )):
        rows = sorted(grouped[episode], key=lambda row: (row.action_decision_ts, row.decision_id))
        if any(later.action_decision_ts <= earlier.action_decision_ts
               for earlier, later in zip(rows, rows[1:])):
            raise ChronologicalReplayError("episode decisions must have strictly increasing clocks")
        for earlier, later in zip(rows, rows[1:]):
            if earlier.done:
                raise ChronologicalReplayError("terminal transitions cannot have later episode rows")
            if earlier.next_state is None or dict(earlier.next_state) != dict(later.state):
                raise ChronologicalReplayError("adjacent replay states must be contiguous and linked")
            if (earlier.next_state_available_at is None
                    or earlier.next_state_available_at > later.state_available_at):
                raise ChronologicalReplayError("successor state must be available before its next decision")
        if len(rows) < window_size:
            continue
        for start in range(0, len(rows) - window_size + 1, stride):
            block = tuple(rows[start:start + window_size])
            body = {
                "schema": "fb.learning.chronological_replay_window.v1",
                "episode": {name: getattr(episode, name) for name in episode.__dataclass_fields__},
                "ordinal": start // stride,
                "transition_hashes": [row.row_sha256 for row in block],
                "decision_ids": [row.decision_id for row in block],
            }
            digest = hashlib.sha256(json.dumps(
                body, sort_keys=True, separators=(",", ":"), allow_nan=False,
            ).encode()).hexdigest()
            windows.append(ReplayWindow(
                episode, start // stride, block,
                block[0].action_decision_ts.isoformat(),
                block[-1].action_decision_ts.isoformat(), digest,
            ))
    if not windows:
        raise ChronologicalReplayError("no episode contains the requested contiguous replay window")
    windows.sort(key=lambda window: (
        window.transitions[0].action_decision_ts,
        window.episode.account_id, window.episode.episode_id, window.ordinal,
    ))
    source_material = {
        "dataset_as_of": dataset_as_of.isoformat(),
        "transition_hashes": sorted(row.row_sha256 for row in transitions),
        "eligibility_hashes": sorted(row.report_sha256 for row in reward_eligibility),
    }
    source_digest = hashlib.sha256(json.dumps(
        source_material, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    replay_body = {
        "source_manifest_sha256": source_digest,
        "window_size": window_size, "stride": stride,
        "window_hashes": [window.window_sha256 for window in windows],
        "shuffle_applied": False,
    }
    replay_digest = hashlib.sha256(json.dumps(
        replay_body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return ChronologicalReplay(
        window_size, stride, tuple(windows), len(grouped), len(transitions),
        source_digest, replay_digest, False,
    )


__all__ = ["ChronologicalReplay", "ChronologicalReplayError", "ReplayWindow",
           "build_chronological_replay"]
