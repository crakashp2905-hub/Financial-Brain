"""Matched same-state action panel for offline-RL algorithm comparisons."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Mapping

_SHA = re.compile(r"^[0-9a-f]{64}$")
REQUIRED_ALGORITHMS = ("CQL", "IQL", "BC", "FQI", "CONTEXTUAL_BANDIT", "DETERMINISTIC")


class OfflineAlgorithmPanelError(ValueError):
    """Invalid frozen algorithm panel or non-matched decision sample."""


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise OfflineAlgorithmPanelError("timestamps must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class PolicyPanelDecision:
    sequence: int
    decision_id: str
    episode_id: str
    decided_at: datetime
    state_sha256: str
    feasible_actions: tuple[str, ...]
    actions_by_policy: Mapping[str, str]

    def __post_init__(self) -> None:
        if type(self.sequence) is not int or self.sequence < 1:
            raise OfflineAlgorithmPanelError("sequence must be a positive integer")
        if any(not isinstance(value, str) or not value.strip()
               for value in (self.decision_id, self.episode_id)):
            raise OfflineAlgorithmPanelError("decision and episode IDs are required")
        object.__setattr__(self, "decided_at", _utc(self.decided_at))
        if not isinstance(self.state_sha256, str) or _SHA.fullmatch(self.state_sha256) is None:
            raise OfflineAlgorithmPanelError("same-state SHA-256 is required")
        if (not isinstance(self.feasible_actions, tuple) or not self.feasible_actions
                or len(set(self.feasible_actions)) != len(self.feasible_actions)
                or any(not isinstance(value, str) or not value.strip() for value in self.feasible_actions)):
            raise OfflineAlgorithmPanelError("frozen feasible action set is required")
        actions = dict(self.actions_by_policy)
        if not actions or any(not isinstance(name, str) or not name.strip()
                              or not isinstance(action, str) or not action.strip()
                              for name, action in actions.items()):
            raise OfflineAlgorithmPanelError("action for every named policy is required")
        if any(action not in self.feasible_actions for action in actions.values()):
            raise OfflineAlgorithmPanelError("every policy action must be feasible in the matched state")
        object.__setattr__(self, "actions_by_policy", MappingProxyType(actions))


@dataclass(frozen=True, slots=True)
class OfflineAlgorithmPanelReport:
    policy_hashes: Mapping[str, str]
    decision_count: int
    episode_count: int
    pairwise_action_agreement: Mapping[str, float]
    switch_rate: Mapping[str, float]
    sample_sha256: str
    result_sha256: str
    economic_performance: str = "NOT_ESTIMATED_ACTION_PANEL_ONLY"
    promotion_authorized: bool = False


def compare_offline_algorithm_panel(
    decisions: tuple[PolicyPanelDecision, ...], *, policy_hashes: Mapping[str, str],
    policies_frozen_at: datetime, required_algorithms: tuple[str, ...] = REQUIRED_ALGORITHMS,
) -> OfflineAlgorithmPanelReport:
    """Compare policy actions on identical pre-frozen states; returns no economic score."""
    if (not isinstance(decisions, tuple) or not decisions
            or any(not isinstance(row, PolicyPanelDecision) for row in decisions)):
        raise OfflineAlgorithmPanelError("nonempty typed matched decisions are required")
    hashes = dict(policy_hashes)
    if (not isinstance(required_algorithms, tuple) or not required_algorithms
            or len(set(required_algorithms)) != len(required_algorithms)
            or set(hashes) != set(required_algorithms)):
        raise OfflineAlgorithmPanelError("exact required frozen algorithm identities are required")
    if any(not isinstance(name, str) or not name.strip() or not isinstance(value, str)
           or _SHA.fullmatch(value) is None for name, value in hashes.items()):
        raise OfflineAlgorithmPanelError("every policy needs a lowercase SHA-256 identity")
    if len(set(hashes.values())) != len(hashes):
        raise OfflineAlgorithmPanelError("each algorithm needs a distinct frozen policy identity")
    frozen = _utc(policies_frozen_at)
    ordered = tuple(sorted(decisions, key=lambda row: row.sequence))
    sequences = tuple(row.sequence for row in ordered)
    if sequences != tuple(range(sequences[0], sequences[0] + len(ordered))):
        raise OfflineAlgorithmPanelError("matched sample sequence cannot omit observations")
    if len({row.decision_id for row in ordered}) != len(ordered):
        raise OfflineAlgorithmPanelError("decision IDs must be unique")
    if any(row.decided_at < frozen for row in ordered):
        raise OfflineAlgorithmPanelError("every policy must be frozen before the matched sample")
    if any(set(row.actions_by_policy) != set(required_algorithms) for row in ordered):
        raise OfflineAlgorithmPanelError("every matched state needs an action from every required algorithm")
    if any(later.decided_at < earlier.decided_at for earlier, later in zip(ordered, ordered[1:])):
        raise OfflineAlgorithmPanelError("matched sample must be chronological")
    pairwise: dict[str, float] = {}
    for index, left in enumerate(required_algorithms):
        for right in required_algorithms[index + 1:]:
            pairwise[f"{left}_vs_{right}"] = sum(
                row.actions_by_policy[left] == row.actions_by_policy[right] for row in ordered
            ) / len(ordered)
    switches: dict[str, float] = {}
    for name in required_algorithms:
        within = [(left, right) for left, right in zip(ordered, ordered[1:])
                  if left.episode_id == right.episode_id]
        switches[name] = (sum(left.actions_by_policy[name] != right.actions_by_policy[name]
                               for left, right in within) / len(within)) if within else 0.0
    sample_body = [{"decision_id": row.decision_id, "episode_id": row.episode_id,
                    "state_sha256": row.state_sha256, "feasible_actions": row.feasible_actions}
                   for row in ordered]
    sample_hash = hashlib.sha256(json.dumps(sample_body, sort_keys=True,
                                             separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    body = {"schema": "fb.learning.offline_algorithm_action_panel.v1",
            "policy_hashes": hashes, "frozen_at": frozen.isoformat(),
            "decision_count": len(ordered), "sample_sha256": sample_hash,
            "pairwise_action_agreement": pairwise, "switch_rate": switches,
            "economic_performance": "NOT_ESTIMATED_ACTION_PANEL_ONLY",
            "promotion_authorized": False}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return OfflineAlgorithmPanelReport(MappingProxyType(dict(sorted(hashes.items())),),
                                       len(ordered), len({row.episode_id for row in ordered}),
                                       MappingProxyType(pairwise), MappingProxyType(switches),
                                       sample_hash, digest)


__all__ = ["OfflineAlgorithmPanelError", "OfflineAlgorithmPanelReport", "PolicyPanelDecision",
           "REQUIRED_ALGORITHMS", "compare_offline_algorithm_panel"]
