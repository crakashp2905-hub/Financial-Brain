"""Research-only epsilon-greedy selection with observation-only shadow mode."""
from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Mapping

from financial_brain.learning.bandit_arms import BanditArmRegistry


class BanditPolicyError(ValueError):
    """Invalid policy input or unsupported selection mode."""


class BanditRunMode(StrEnum):
    OFFLINE_BENCHMARK = "OFFLINE_BENCHMARK"
    SHADOW_OBSERVATION = "SHADOW_OBSERVATION"


@dataclass(frozen=True, slots=True)
class EpsilonGreedyDecision:
    mode: BanditRunMode
    selected_arm: str | None
    observation_candidate_arm: str | None
    behavior_probabilities: Mapping[str, float]
    observation_only: bool
    physical_execution_authorized: bool
    decision_sha256: str


def epsilon_greedy_decision(
    *, decision_id: str, registry: BanditArmRegistry,
    score_bps: Mapping[str, float], epsilon: float, seed: str,
    mode: BanditRunMode,
) -> EpsilonGreedyDecision:
    """Select offline actions or shadow observation targets from eligible arms.

    The shadow mode never emits an action to execute. It only records a candidate
    arm for passive observation; offline randomized choices are benchmark-only.
    """
    if (not isinstance(decision_id, str) or not decision_id.strip()
            or not isinstance(seed, str) or not seed.strip()):
        raise BanditPolicyError("decision ID and deterministic seed are required")
    if isinstance(epsilon, bool) or not math.isfinite(epsilon) or not 0 <= epsilon <= 1:
        raise BanditPolicyError("epsilon must be finite and in [0, 1]")
    if not isinstance(mode, BanditRunMode):
        raise BanditPolicyError("mode must be selected from the closed BanditRunMode enum")
    available = registry.available_arm_ids
    if not available:
        raise BanditPolicyError("CASH must be available as a permanent fallback")
    if any(arm not in available for arm in score_bps):
        raise BanditPolicyError("scores cannot include ineligible or unregistered arms")
    scores = {arm: score_bps.get(arm, 0.0) for arm in available}
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or not math.isfinite(value) for value in scores.values()):
        raise BanditPolicyError("all arm scores must be finite")

    if mode is BanditRunMode.OFFLINE_BENCHMARK:
        candidates = available
        best_score = max(scores.values())
        greedy = tuple(arm for arm in candidates if scores[arm] == best_score)
        probabilities = {
            arm: epsilon / len(candidates)
            + ((1 - epsilon) / len(greedy) if arm in greedy else 0.0)
            for arm in candidates
        }
        seed_value = int.from_bytes(hashlib.sha256(
            f"{seed}\0{decision_id}".encode("utf-8")).digest()[:8], "big")
        rng = random.Random(seed_value)
        selected = rng.choices(candidates, weights=[probabilities[arm] for arm in candidates], k=1)[0]
        observed = None
    else:
        candidates = tuple(arm for arm in available if arm != "CASH")
        if not candidates:
            selected, observed = None, None
            probabilities = {"CASH": 1.0}
        else:
            best_score = max(scores[arm] for arm in candidates)
            greedy = tuple(arm for arm in candidates if scores[arm] == best_score)
            probabilities = {
                arm: epsilon / len(candidates)
                + ((1 - epsilon) / len(greedy) if arm in greedy else 0.0)
                for arm in candidates
            }
            seed_value = int.from_bytes(hashlib.sha256(
                f"{seed}\0{decision_id}".encode("utf-8")).digest()[:8], "big")
            rng = random.Random(seed_value)
            selected = None
            observed = rng.choices(candidates, weights=[probabilities[arm] for arm in candidates], k=1)[0]

    payload = {
        "decision_id": decision_id, "mode": mode.value,
        "registry_sha256": registry.registry_sha256, "scores_bps": scores,
        "epsilon": epsilon, "seed": seed,
        "selected_arm": selected, "observation_candidate_arm": observed,
        "behavior_probabilities": probabilities,
    }
    digest = hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    return EpsilonGreedyDecision(
        mode, selected, observed, MappingProxyType(probabilities),
        observation_only=mode is BanditRunMode.SHADOW_OBSERVATION,
        physical_execution_authorized=False, decision_sha256=digest,
    )


__all__ = [
    "BanditPolicyError", "BanditRunMode", "EpsilonGreedyDecision", "epsilon_greedy_decision",
]
