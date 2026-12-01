"""Matched action-level comparison of learned, cloned, and legacy policies."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class OfflinePolicyComparisonError(ValueError):
    """Invalid frozen policy identity, same-state decision, or feasible action set."""


def _aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise OfflinePolicyComparisonError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _sha(value: str, field: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise OfflinePolicyComparisonError(f"{field} must be lowercase SHA-256")
    return value


@dataclass(frozen=True, slots=True)
class MatchedPolicyDecision:
    sequence: int
    decision_id: str
    episode_id: str
    decided_at: datetime
    same_state_sha256: str
    eligible_actions: tuple[str, ...]
    learned_action: str
    cloned_action: str
    legacy_action: str

    def __post_init__(self) -> None:
        if type(self.sequence) is not int or self.sequence < 1:
            raise OfflinePolicyComparisonError("decision sequence must be a positive integer")
        for field in ("decision_id", "episode_id", "learned_action", "cloned_action", "legacy_action"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise OfflinePolicyComparisonError(f"{field} is required")
        object.__setattr__(self, "decided_at", _aware(self.decided_at, "decided_at"))
        _sha(self.same_state_sha256, "same_state_sha256")
        if (not isinstance(self.eligible_actions, tuple) or not self.eligible_actions
                or any(not isinstance(action, str) or not action.strip()
                       for action in self.eligible_actions)
                or len(set(self.eligible_actions)) != len(self.eligible_actions)):
            raise OfflinePolicyComparisonError("unique frozen feasible action set is required")
        if any(action not in self.eligible_actions for action in
               (self.learned_action, self.cloned_action, self.legacy_action)):
            raise OfflinePolicyComparisonError("every policy action must be feasible for the same state")


@dataclass(frozen=True, slots=True)
class OfflinePolicyComparisonReport:
    learned_policy_sha256: str
    cloned_policy_sha256: str
    legacy_policy_sha256: str
    decision_count: int
    unique_episode_count: int
    pairwise_action_agreement: dict[str, float]
    policy_switch_rate: dict[str, float]
    learned_vs_legacy_divergence_count: int
    action_support_sha256: str
    result_sha256: str
    economic_performance: str = "NOT_ESTIMATED_ACTION_COMPARISON_ONLY"
    simulator_rollout_included: bool = False


def compare_offline_policy_actions(
    decisions: tuple[MatchedPolicyDecision, ...], *,
    learned_policy_sha256: str, cloned_policy_sha256: str, legacy_policy_sha256: str,
    policies_frozen_at: datetime,
) -> OfflinePolicyComparisonReport:
    """Compare the three policies on identical decision states and logged support.

    The function reports pairwise action agreement and per-policy switches only.
    It intentionally consumes no rewards/P&L and performs no simulator rollout.
    """
    hashes = (learned_policy_sha256, cloned_policy_sha256, legacy_policy_sha256)
    for value, field in zip(hashes, ("learned", "cloned", "legacy"), strict=True):
        _sha(value, f"{field}_policy_sha256")
    if len(set(hashes)) != 3:
        raise OfflinePolicyComparisonError("learned, cloned, and legacy policies need distinct frozen identities")
    frozen = _aware(policies_frozen_at, "policies_frozen_at")
    if (not isinstance(decisions, tuple) or not decisions
            or any(not isinstance(row, MatchedPolicyDecision) for row in decisions)):
        raise OfflinePolicyComparisonError("nonempty matched policy decisions are required")
    ordered = tuple(sorted(decisions, key=lambda row: row.sequence))
    sequences = tuple(row.sequence for row in ordered)
    if sequences != tuple(range(sequences[0], sequences[0] + len(ordered))):
        raise OfflinePolicyComparisonError("matched decision sequence cannot omit observations")
    if len({row.decision_id for row in ordered}) != len(ordered):
        raise OfflinePolicyComparisonError("decision IDs must be unique")
    if any(row.decided_at < frozen for row in ordered):
        raise OfflinePolicyComparisonError("all policies must be frozen before evaluation decisions")
    if any(later.decided_at < earlier.decided_at
           for earlier, later in zip(ordered, ordered[1:])):
        raise OfflinePolicyComparisonError("evaluation decision times must be chronological")
    pairs = {
        "learned_vs_cloned": sum(a.learned_action == a.cloned_action for a in ordered) / len(ordered),
        "learned_vs_legacy": sum(a.learned_action == a.legacy_action for a in ordered) / len(ordered),
        "cloned_vs_legacy": sum(a.cloned_action == a.legacy_action for a in ordered) / len(ordered),
    }
    switches: dict[str, float] = {}
    for name in ("learned_action", "cloned_action", "legacy_action"):
        within = [(left, right) for left, right in zip(ordered, ordered[1:], strict=False)
                  if left.episode_id == right.episode_id]
        switches[name.removesuffix("_action")] = (
            sum(getattr(left, name) != getattr(right, name) for left, right in within) / len(within)
            if within else 0.0
        )
    divergence_count = sum(row.learned_action != row.legacy_action for row in ordered)
    support_hash = hashlib.sha256(json.dumps(
        [(row.decision_id, row.same_state_sha256, row.eligible_actions) for row in ordered],
        sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    body = {
        "schema": "fb.learning.offline_policy_action_comparison.v1",
        "policy_hashes": hashes, "policies_frozen_at": frozen.isoformat(),
        "decision_count": len(ordered),
        "episode_count": len({row.episode_id for row in ordered}),
        "pairwise_action_agreement": pairs, "policy_switch_rate": switches,
        "learned_vs_legacy_divergence_count": divergence_count,
        "action_support_sha256": support_hash,
        "economic_performance": "NOT_ESTIMATED_ACTION_COMPARISON_ONLY",
        "simulator_rollout_included": False,
    }
    digest = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return OfflinePolicyComparisonReport(
        learned_policy_sha256, cloned_policy_sha256, legacy_policy_sha256, len(ordered),
        len({row.episode_id for row in ordered}), pairs, switches,
        divergence_count, support_hash, digest,
    )


__all__ = ["MatchedPolicyDecision", "OfflinePolicyComparisonError",
           "OfflinePolicyComparisonReport", "compare_offline_policy_actions"]
