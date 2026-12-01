"""Support-checked sequential off-policy evaluation with conservative abstention.

Implements trajectory importance sampling (TIS), per-decision importance sampling
(PDIS), and per-decision self-normalized IS. Full action distributions are required at
each decision. Weight explosion, unsupported target actions, low effective sample size,
or a wide empirical-Bernstein interval return NO_VALID_OPE rather than an optimistic
policy score. The intervals assume independent episodes; callers must define independent
episode boundaries and separately handle clustered dependence across sessions/instruments.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Mapping

from .behavior_logging import BehaviorPolicyLoggingReceipt
from .trajectory import TransitionEvidence


class SequentialOPEError(ValueError):
    """Malformed trajectory, invalid support, chronology or OPE configuration."""


def _aware(value: datetime, label: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise SequentialOPEError(f"{label} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _probabilities(values: Mapping[str, float], label: str) -> None:
    if not values or any(not isinstance(action, str) or not action.strip() for action in values):
        raise SequentialOPEError(f"{label} probabilities require named actions")
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or not math.isfinite(value) or not 0 <= value <= 1 for value in values.values()):
        raise SequentialOPEError(f"{label} probabilities must be finite and in [0, 1]")
    if not math.isclose(sum(values.values()), 1.0, rel_tol=0.0, abs_tol=1e-9):
        raise SequentialOPEError(f"{label} probabilities must sum to one")


@dataclass(frozen=True, slots=True)
class LoggedTrajectoryStep:
    episode_id: str
    decision_id: str
    decision_at: datetime
    reward_matured_at: datetime
    eligible_actions: tuple[str, ...]
    chosen_action: str
    behavior_probabilities: Mapping[str, float]
    target_probabilities: Mapping[str, float]
    reward: float
    evidence: TransitionEvidence
    source_event_sha256: str
    done: bool = False
    behavior_logging_receipt: BehaviorPolicyLoggingReceipt | None = None

    def __post_init__(self) -> None:
        if not self.episode_id.strip() or not self.decision_id.strip():
            raise SequentialOPEError("episode and decision IDs are required")
        if not isinstance(self.eligible_actions, tuple) or not self.eligible_actions:
            raise SequentialOPEError("explicit eligible action tuple is required")
        if len(set(self.eligible_actions)) != len(self.eligible_actions) or any(
            not action.strip() for action in self.eligible_actions
        ):
            raise SequentialOPEError("eligible actions must be unique non-empty names")
        if self.chosen_action not in self.eligible_actions:
            raise SequentialOPEError("chosen action is outside the eligible support")
        _probabilities(self.behavior_probabilities, "behavior")
        _probabilities(self.target_probabilities, "target")
        if set(self.behavior_probabilities) != set(self.eligible_actions) or set(
            self.target_probabilities
        ) != set(self.eligible_actions):
            raise SequentialOPEError("behavior, target and eligible support must be identical")
        if not math.isfinite(self.reward):
            raise SequentialOPEError("reward must be finite")
        if not isinstance(self.evidence, TransitionEvidence):
            raise SequentialOPEError("evidence class must be explicit")
        decision = _aware(self.decision_at, "decision_at")
        matured = _aware(self.reward_matured_at, "reward_matured_at")
        if matured < decision:
            raise SequentialOPEError("reward cannot mature before its decision")
        digest = self.source_event_sha256
        if (not isinstance(digest, str) or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)):
            raise SequentialOPEError("source event must be a lowercase SHA-256")
        if type(self.done) is not bool:
            raise SequentialOPEError("done must be boolean")
        object.__setattr__(self, "decision_at", decision)
        object.__setattr__(self, "reward_matured_at", matured)
        if self.behavior_logging_receipt is not None and not self.behavior_logging_receipt.validates(
            decision_id=self.decision_id, probabilities=self.behavior_probabilities,
            decision_at=decision, source_event_sha256=self.source_event_sha256,
        ):
            raise SequentialOPEError("behavior-policy receipt does not bind this decision, distribution and event")


@dataclass(frozen=True, slots=True)
class SequentialOPEConfig:
    max_horizon: int = 100
    max_cumulative_weight: float = 100.0
    min_episodes: int = 30
    min_effective_sample_size: float = 20.0
    max_confidence_radius: float = 1.0
    confidence_level: float = 0.95
    max_abs_reward: float = 1_000_000.0

    def __post_init__(self) -> None:
        if type(self.max_horizon) is not int or self.max_horizon <= 0:
            raise SequentialOPEError("max_horizon must be a positive integer")
        if type(self.min_episodes) is not int or self.min_episodes < 2:
            raise SequentialOPEError("min_episodes must be at least two")
        if any(not math.isfinite(value) or value <= 0 for value in (
            self.max_cumulative_weight, self.min_effective_sample_size,
            self.max_confidence_radius, self.max_abs_reward,
        )):
            raise SequentialOPEError("weight, sample-size, reward and interval bounds must be positive")
        if not math.isfinite(self.confidence_level) or not 0.5 < self.confidence_level < 1:
            raise SequentialOPEError("confidence_level must be in (0.5, 1)")


def evaluate_sequential_policy(steps: tuple[LoggedTrajectoryStep, ...], *,
                               variant_id: str,
                               config: SequentialOPEConfig = SequentialOPEConfig()) -> dict[str, object]:
    """Evaluate a fixed target policy on complete logged episodes or abstain.

    Returns TIS, PDIS, per-decision SNIS, per-depth effective sample sizes, empirical
    Bernstein uncertainty for episode-level PDIS, and a deterministic report hash.
    No estimate is returned when action support or the configured stability gates fail.
    """
    if not variant_id.strip():
        raise SequentialOPEError("predeclared target-policy variant ID is required")
    if not steps:
        return _abstain(variant_id, 0, "NO_LOGGED_STEPS")
    if len({step.decision_id for step in steps}) != len(steps):
        raise SequentialOPEError("decision IDs must be unique")
    if any(step.behavior_logging_receipt is None for step in steps):
        return _abstain(variant_id, len({step.episode_id for step in steps}),
                        "BEHAVIOR_PROPENSITY_RECEIPT_MISSING")
    episodes: dict[str, list[LoggedTrajectoryStep]] = defaultdict(list)
    for step in steps:
        if abs(step.reward) > config.max_abs_reward:
            raise SequentialOPEError("reward exceeds the frozen absolute bound")
        episodes[step.episode_id].append(step)
    if len(episodes) < config.min_episodes:
        return _abstain(variant_id, len(episodes), "INSUFFICIENT_EPISODES")

    ordered: list[list[LoggedTrajectoryStep]] = []
    for episode_id, rows in sorted(episodes.items()):
        sequence = sorted(rows, key=lambda row: row.decision_at)
        if len(sequence) > config.max_horizon:
            return _abstain(variant_id, len(episodes), "HORIZON_EXCEEDS_FROZEN_LIMIT")
        if any(a.decision_at >= b.decision_at for a, b in zip(sequence, sequence[1:])):
            raise SequentialOPEError(f"episode decisions are not strictly ordered: {episode_id}")
        if any(row.done for row in sequence[:-1]) or not sequence[-1].done:
            raise SequentialOPEError(f"episode must have exactly one terminal final transition: {episode_id}")
        for row in sequence:
            for action, target_probability in row.target_probabilities.items():
                if target_probability > 0 and row.behavior_probabilities[action] <= 0:
                    return _abstain(variant_id, len(episodes), "TARGET_ACTION_OUTSIDE_BEHAVIOR_SUPPORT")
            if row.behavior_probabilities[row.chosen_action] <= 0:
                return _abstain(variant_id, len(episodes), "LOGGED_ACTION_HAS_ZERO_BEHAVIOR_PROBABILITY")
        ordered.append(sequence)

    trajectory_weights: list[float] = []
    trajectory_returns: list[float] = []
    pdis_values: list[float] = []
    depth_weights: dict[int, list[float]] = defaultdict(list)
    depth_weighted_rewards: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for sequence in ordered:
        cumulative = 1.0
        pdis = 0.0
        total_reward = 0.0
        for depth, row in enumerate(sequence):
            behavior = row.behavior_probabilities[row.chosen_action]
            target = row.target_probabilities[row.chosen_action]
            cumulative *= target / behavior
            if not math.isfinite(cumulative) or cumulative > config.max_cumulative_weight:
                return _abstain(variant_id, len(episodes), "CUMULATIVE_IMPORTANCE_WEIGHT_EXPLODED",
                                max_observed_weight=cumulative if math.isfinite(cumulative) else None)
            pdis += cumulative * row.reward
            total_reward += row.reward
            depth_weights[depth].append(cumulative)
            depth_weighted_rewards[depth].append((cumulative, row.reward))
        trajectory_weights.append(cumulative)
        trajectory_returns.append(total_reward)
        pdis_values.append(pdis)

    effective_sizes = {str(depth): _ess(weights) for depth, weights in sorted(depth_weights.items())}
    minimum_ess = min(effective_sizes.values(), default=0.0)
    if minimum_ess < config.min_effective_sample_size:
        return _abstain(variant_id, len(episodes), "INSUFFICIENT_EFFECTIVE_SAMPLE_SIZE",
                        min_effective_sample_size=minimum_ess, effective_sample_sizes=effective_sizes)

    tis = sum(weight * reward for weight, reward in zip(trajectory_weights, trajectory_returns,
                                                       strict=True)) / len(ordered)
    pdis = sum(pdis_values) / len(ordered)
    snis_by_depth = {}
    for depth, pairs in sorted(depth_weighted_rewards.items()):
        denominator = sum(weight for weight, _ in pairs)
        snis_by_depth[str(depth)] = (sum(weight * reward for weight, reward in pairs) / denominator
                                     if denominator else None)
    snis = sum(float(value) for value in snis_by_depth.values() if value is not None)

    sample_variance = _sample_variance(pdis_values)
    stderr = math.sqrt(sample_variance / len(pdis_values))
    bound = config.max_horizon * config.max_cumulative_weight * config.max_abs_reward
    log_term = math.log(3.0 / (1.0 - config.confidence_level))
    radius = math.sqrt(2.0 * sample_variance * log_term / len(pdis_values)) + (
        3.0 * bound * log_term / len(pdis_values))
    if not all(math.isfinite(value) for value in (tis, pdis, snis, sample_variance, stderr, radius)):
        return _abstain(variant_id, len(episodes), "NONFINITE_ESTIMATOR_OR_VARIANCE")
    if radius > config.max_confidence_radius:
        return _abstain(variant_id, len(episodes), "CONFIDENCE_RADIUS_EXCEEDS_FROZEN_LIMIT",
                        pdis_estimate=pdis, standard_error=stderr, confidence_radius=radius,
                        min_effective_sample_size=minimum_ess, effective_sample_sizes=effective_sizes)

    alpha = 1.0 - config.confidence_level
    report: dict[str, object] = {
        "schema": "fb.learning.sequential-ope.v1", "status": "OPE_ESTIMATE",
        "reason": None, "variant_id": variant_id, "episode_count": len(ordered),
        "step_count": len(steps), "estimators": {"trajectory_is": tis,
            "per_decision_is": pdis, "per_decision_self_normalized_is": snis,
            "per_decision_snis_by_depth": snis_by_depth},
        "diagnostics": {"min_effective_sample_size": minimum_ess,
            "effective_sample_sizes_by_depth": effective_sizes,
            "max_trajectory_weight": max(trajectory_weights, default=0.0),
            "max_cumulative_weight": config.max_cumulative_weight,
            "episode_return_bound": bound,
            "per_decision_pdis_sample_variance": sample_variance,
            "per_decision_pdis_standard_error": stderr},
        "confidence_interval": {"level": config.confidence_level, "method": "EMPIRICAL_BERNSTEIN_EPISODE_LEVEL",
            "radius": radius, "lower": max(-bound, pdis - radius), "upper": min(bound, pdis + radius),
            "alpha": alpha},
        "evidence_classes": sorted({row.evidence.value for row in steps}),
        "behavior_policy_versions": sorted({row.behavior_logging_receipt.behavior_policy_version
                                             for row in steps if row.behavior_logging_receipt is not None}),
        "research_only": True, "promotion_authorized": False,
        "uncertainty_limit": "Episode independence is assumed for this interval; cluster by session/instrument externally.",
    }
    canonical = json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {**report, "report_sha256": hashlib.sha256(canonical.encode()).hexdigest()}


def _ess(weights: list[float]) -> float:
    total = sum(weights)
    squares = sum(weight * weight for weight in weights)
    return total * total / squares if squares else 0.0


def _sample_variance(values: list[float]) -> float:
    if len(values) < 2:
        return math.inf
    mean = sum(values) / len(values)
    return sum((value - mean) ** 2 for value in values) / (len(values) - 1)


def _abstain(variant_id: str, episode_count: int, reason: str, **diagnostics: object) -> dict[str, object]:
    return {"schema": "fb.learning.sequential-ope.v1", "status": "NO_VALID_OPE",
            "reason": reason, "variant_id": variant_id, "episode_count": episode_count,
            "estimators": {}, "diagnostics": diagnostics, "confidence_interval": None,
            "research_only": True, "promotion_authorized": False}


__all__ = ["LoggedTrajectoryStep", "SequentialOPEConfig", "SequentialOPEError",
           "evaluate_sequential_policy"]
