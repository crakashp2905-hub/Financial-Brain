"""Regime-aware contextual selection with explicit UNPROVEN arm cold starts."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from .contextual_selection import (
    ActionFeatures,
    ContextualSelectionError,
    LinearSelectionConfig,
    LoggedReward,
    select_with_confidence_abstention,
)

class RegimeSelectionError(ValueError):
    """Invalid regime identity, cold-start threshold, or action support."""


class ArmProofState(StrEnum):
    PROVEN = "PROVEN"
    UNPROVEN = "UNPROVEN"


@dataclass(frozen=True, slots=True)
class RegimeAwareSelection:
    selected_action: str
    behavior_probabilities: Mapping[str, float]
    arm_states: Mapping[str, ArmProofState]
    support_counts: Mapping[str, int]
    regime_id: str
    previous_regime_id: str | None
    regime_changed: bool
    confidence_abstained: bool
    reason_code: str | None
    model_sha256: str
    decision_sha256: str
    physical_execution_authorized: bool = False


def select_regime_aware(
    *, decision_id: str, regime_id: str, previous_regime_id: str | None,
    actions: tuple[ActionFeatures, ...], history: tuple[LoggedReward, ...],
    config: LinearSelectionConfig, minimum_matured_observations_per_arm: int,
    algorithm: str = "LINEAR_UCB",
) -> RegimeAwareSelection:
    """Use only mature history from the current regime; otherwise abstain to CASH.

    Historical observations from another regime never confer PROVEN status after a
    regime change. Arms below the fixed current-regime support threshold receive zero
    probability, so UCB uncertainty cannot turn an untested arm into an optimistic
    selection. The caller remains responsible for supplying genuine matured outcomes.
    """
    if not isinstance(decision_id, str) or not decision_id.strip():
        raise RegimeSelectionError("decision ID is required")
    if not isinstance(regime_id, str) or not regime_id.strip():
        raise RegimeSelectionError("current regime ID is required")
    if previous_regime_id is not None and (
        not isinstance(previous_regime_id, str) or not previous_regime_id.strip()
    ):
        raise RegimeSelectionError("previous regime ID must be absent or nonblank")
    if (type(minimum_matured_observations_per_arm) is not int
            or minimum_matured_observations_per_arm < 1):
        raise RegimeSelectionError("per-arm maturity threshold must be a positive integer")
    if not isinstance(config, LinearSelectionConfig):
        raise RegimeSelectionError("typed frozen contextual selection config is required")
    if not isinstance(actions, tuple) or not actions or any(
        not isinstance(action, ActionFeatures) for action in actions
    ):
        raise RegimeSelectionError("typed action support is required")
    ids = tuple(action.action_id for action in actions)
    if "CASH" not in ids or len(set(ids)) != len(ids):
        raise RegimeSelectionError("actions must be unique and keep CASH available")
    if not isinstance(history, tuple) or any(not isinstance(row, LoggedReward) for row in history):
        raise RegimeSelectionError("typed mature reward history is required")
    current_history = tuple(row for row in history if row.regime_id == regime_id)
    counts = {action_id: sum(row.action_id == action_id for row in current_history)
              for action_id in ids}
    arm_states = {
        action_id: (ArmProofState.PROVEN if action_id == "CASH"
                    or counts[action_id] >= minimum_matured_observations_per_arm
                    else ArmProofState.UNPROVEN)
        for action_id in ids
    }
    proven = tuple(action for action in actions
                   if action.action_id == "CASH"
                   or arm_states[action.action_id] is ArmProofState.PROVEN)
    filtered_history = tuple(row for row in current_history
                             if arm_states.get(row.action_id) is ArmProofState.PROVEN)
    changed = previous_regime_id is not None and previous_regime_id != regime_id
    reason: str | None

    if len(proven) == 1:
        selected = "CASH"
        probabilities = {action_id: float(action_id == "CASH") for action_id in ids}
        reason = "REGIME_CHANGE_COLD_START" if changed else "NO_PROVEN_ARM_FOR_REGIME"
        model_payload = {
            "regime_id": regime_id, "regime_history": [
                (row.action_id, row.features, row.after_cost_reward_bps, row.regime_id)
                for row in filtered_history
            ], "config_sha256": hashlib.sha256(json.dumps(
                {name: getattr(config, name) for name in config.__dataclass_fields__},
                sort_keys=True, separators=(",", ":"), allow_nan=False,
            ).encode()).hexdigest(),
        }
        model_hash = hashlib.sha256(json.dumps(
            model_payload, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode()).hexdigest()
        confidence_abstained = True
    else:
        try:
            selection = select_with_confidence_abstention(
                decision_id=decision_id, actions=proven, history=filtered_history,
                config=config, algorithm=algorithm,
            )
        except ContextualSelectionError as exc:
            raise RegimeSelectionError(f"current-regime contextual selection failed: {exc}") from exc
        selected = selection.selected_action
        probabilities = {action_id: float(selection.behavior_probabilities.get(action_id, 0.0))
                         for action_id in ids}
        reason = selection.abstention_reason
        model_hash = selection.model_sha256
        confidence_abstained = selection.confidence_abstained

    body = {
        "decision_id": decision_id, "regime_id": regime_id,
        "previous_regime_id": previous_regime_id, "regime_changed": changed,
        "minimum_matured_observations_per_arm": minimum_matured_observations_per_arm,
        "arm_states": {key: value.value for key, value in sorted(arm_states.items())},
        "support_counts": counts, "selected_action": selected,
        "behavior_probabilities": probabilities, "reason_code": reason,
        "confidence_abstained": confidence_abstained, "model_sha256": model_hash,
    }
    digest = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return RegimeAwareSelection(
        selected, MappingProxyType(probabilities), MappingProxyType(arm_states),
        MappingProxyType(counts), regime_id, previous_regime_id, changed,
        confidence_abstained, reason, model_hash, digest,
    )


__all__ = ["ArmProofState", "RegimeAwareSelection", "RegimeSelectionError", "select_regime_aware"]
