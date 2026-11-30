"""Linear contextual UCB and Thompson selectors with capped action probabilities."""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

import numpy as np


class ContextualSelectionError(ValueError):
    """Invalid action context, reward history, or probability cap."""


@dataclass(frozen=True, slots=True)
class ActionFeatures:
    action_id: str
    features: tuple[float, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.action_id, str) or not self.action_id.strip():
            raise ContextualSelectionError("action ID is required")
        if (not isinstance(self.features, tuple) or not self.features
                or any(isinstance(value, bool) or not isinstance(value, (int, float))
                       or not math.isfinite(value) for value in self.features)):
            raise ContextualSelectionError("action context must be a nonempty finite feature tuple")


@dataclass(frozen=True, slots=True)
class LoggedReward:
    action_id: str
    features: tuple[float, ...]
    after_cost_reward_bps: float
    regime_id: str = "GLOBAL"

    def __post_init__(self) -> None:
        if not isinstance(self.action_id, str) or not self.action_id.strip():
            raise ContextualSelectionError("reward action ID is required")
        if (not isinstance(self.features, tuple) or not self.features
                or any(isinstance(value, bool) or not isinstance(value, (int, float))
                       or not math.isfinite(value) for value in self.features)):
            raise ContextualSelectionError("reward context must be a nonempty finite feature tuple")
        if (isinstance(self.after_cost_reward_bps, bool)
                or not isinstance(self.after_cost_reward_bps, (int, float))
                or not math.isfinite(self.after_cost_reward_bps)):
            raise ContextualSelectionError("reward must be a finite after-cost value")
        if not isinstance(self.regime_id, str) or not self.regime_id.strip():
            raise ContextualSelectionError("reward regime ID must be a nonblank frozen label")


@dataclass(frozen=True, slots=True)
class LinearSelectionConfig:
    regularization: float = 1.0
    reward_noise_bps: float = 100.0
    confidence_scale: float = 1.645
    probability_temperature: float = 25.0
    max_action_probability: float = 0.6
    seed: str = "contextual-linear-selector-v1"

    def __post_init__(self) -> None:
        for name in ("regularization", "reward_noise_bps", "confidence_scale",
                     "probability_temperature", "max_action_probability"):
            value = getattr(self, name)
            if isinstance(value, bool) or not math.isfinite(value):
                raise ContextualSelectionError(f"{name} must be finite")
        if self.regularization <= 0 or self.reward_noise_bps <= 0 \
                or self.confidence_scale < 0 or self.probability_temperature <= 0:
            raise ContextualSelectionError("regularization, noise and temperature must be positive")
        if not 0 < self.max_action_probability <= 1 or not self.seed.strip():
            raise ContextualSelectionError("probability cap must be in (0, 1] and seed is required")


@dataclass(frozen=True, slots=True)
class ContextualSelection:
    algorithm: str
    selected_action: str
    behavior_probabilities: Mapping[str, float]
    estimated_mean_bps: Mapping[str, float]
    uncertainty_bps: Mapping[str, float]
    support_counts: Mapping[str, int]
    model_sha256: str
    decision_sha256: str
    physical_execution_authorized: bool = False


@dataclass(frozen=True, slots=True)
class ConfidenceAbstainingSelection:
    """Selection plus point-in-time intervals and an explicit confidence abstention."""

    algorithm: str
    selected_action: str
    behavior_probabilities: Mapping[str, float]
    action_intervals_bps: Mapping[str, tuple[float, float]]
    confidence_abstained: bool
    abstention_reason: str | None
    model_sha256: str
    decision_sha256: str
    physical_execution_authorized: bool = False


def _posterior(
    actions: tuple[ActionFeatures, ...], history: tuple[LoggedReward, ...],
    config: LinearSelectionConfig,
) -> tuple[dict[str, float], dict[str, float], dict[str, int], str]:
    if (not actions or len({row.action_id for row in actions}) != len(actions)
            or "CASH" not in {row.action_id for row in actions}):
        raise ContextualSelectionError("candidate actions must be unique and retain CASH")
    dimensions = {len(row.features) for row in actions}
    if len(dimensions) != 1:
        raise ContextualSelectionError("all action feature vectors must have identical dimensions")
    dimension = next(iter(dimensions))
    known = {row.action_id for row in actions}
    if any(row.action_id not in known or len(row.features) != dimension for row in history):
        raise ContextualSelectionError("reward history must use candidate actions and feature dimensions")
    if len(history) > 100_000:
        raise ContextualSelectionError("reward history exceeds the bounded fit size")
    alpha = config.regularization
    noise = config.reward_noise_bps
    means: dict[str, float] = {}
    uncertainty: dict[str, float] = {}
    support: dict[str, int] = {}
    rows_by_action = {action_id: [row for row in history if row.action_id == action_id]
                      for action_id in known}
    model_material = []
    for action in actions:
        observations = rows_by_action[action.action_id]
        support[action.action_id] = len(observations)
        if action.action_id == "CASH":
            means[action.action_id] = 0.0
            uncertainty[action.action_id] = 0.0
            continue
        matrix = alpha * np.eye(dimension)
        target = np.zeros(dimension)
        for row in observations:
            vector = np.asarray(row.features, dtype=float)
            matrix += np.outer(vector, vector)
            target += vector * row.after_cost_reward_bps
            model_material.append((row.action_id, row.features, row.after_cost_reward_bps,
                                   row.regime_id))
        inverse = np.linalg.inv(matrix)
        theta = inverse @ target
        vector = np.asarray(action.features, dtype=float)
        variance = max(0.0, float(vector @ inverse @ vector))
        means[action.action_id] = float(vector @ theta)
        uncertainty[action.action_id] = noise * math.sqrt(variance)
    model_payload = {
        "config": {name: getattr(config, name) for name in config.__dataclass_fields__},
        "actions": [(row.action_id, row.features) for row in actions],
        "history": sorted(model_material),
    }
    model_hash = hashlib.sha256(json.dumps(
        model_payload, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    return means, uncertainty, support, model_hash


def _capped_probabilities(
    scores: dict[str, float], *, temperature: float, maximum: float,
) -> dict[str, float]:
    count = len(scores)
    if count == 1 and "CASH" in scores:
        return {"CASH": 1.0}
    if maximum < 1 / count:
        raise ContextualSelectionError("probability cap is below the uniform minimum for this action set")
    peak = max(scores.values())
    weights = {action: math.exp(max(-700.0, (score - peak) / temperature))
               for action, score in scores.items()}
    total = sum(weights.values())
    base = {action: weight / total for action, weight in weights.items()}
    maximum_base = max(base.values())
    if maximum_base <= maximum:
        return base
    uniform = 1 / count
    mix = (maximum_base - maximum) / (maximum_base - uniform)
    return {action: (1 - mix) * probability + mix * uniform
            for action, probability in base.items()}


def _select(
    *, decision_id: str, algorithm: str, scores: dict[str, float], means: dict[str, float],
    uncertainty: dict[str, float], support: dict[str, int], model_hash: str,
    config: LinearSelectionConfig,
) -> ContextualSelection:
    if not isinstance(decision_id, str) or not decision_id.strip():
        raise ContextualSelectionError("decision ID is required")
    probabilities = _capped_probabilities(
        scores, temperature=config.probability_temperature,
        maximum=config.max_action_probability,
    )
    seed = int.from_bytes(hashlib.sha256(
        f"{config.seed}\0{decision_id}\0{algorithm}".encode("utf-8")).digest()[:8], "big")
    rng = np.random.default_rng(seed)
    actions = tuple(sorted(probabilities))
    selected = str(rng.choice(actions, p=[probabilities[action] for action in actions]))
    decision_payload = {
        "decision_id": decision_id, "algorithm": algorithm, "model_sha256": model_hash,
        "selected_action": selected, "probabilities": probabilities,
        "scores": scores, "means": means, "uncertainty": uncertainty,
    }
    digest = hashlib.sha256(json.dumps(
        decision_payload, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    return ContextualSelection(
        algorithm, selected, MappingProxyType(probabilities), MappingProxyType(means),
        MappingProxyType(uncertainty), MappingProxyType(support), model_hash, digest,
    )


def select_linear_ucb(
    *, decision_id: str, actions: tuple[ActionFeatures, ...],
    history: tuple[LoggedReward, ...], config: LinearSelectionConfig,
) -> ContextualSelection:
    """Rank candidate arms by linear posterior mean plus uncertainty bonus."""
    means, uncertainty, support, model_hash = _posterior(actions, history, config)
    scores = {action.action_id: means[action.action_id]
              + config.confidence_scale * uncertainty[action.action_id] for action in actions}
    return _select(decision_id=decision_id, algorithm="LINEAR_UCB", scores=scores,
                   means=means, uncertainty=uncertainty, support=support,
                   model_hash=model_hash, config=config)


def select_linear_thompson(
    *, decision_id: str, actions: tuple[ActionFeatures, ...],
    history: tuple[LoggedReward, ...], config: LinearSelectionConfig,
) -> ContextualSelection:
    """Draw per-arm linear reward parameters from their Gaussian posterior."""
    means, uncertainty, support, model_hash = _posterior(actions, history, config)
    seed = int.from_bytes(hashlib.sha256(
        f"{config.seed}\0{decision_id}\0THOMPSON_DRAW".encode("utf-8")).digest()[:8], "big")
    rng = np.random.default_rng(seed)
    sampled: dict[str, float] = {}
    for action in actions:
        if action.action_id == "CASH":
            sampled[action.action_id] = 0.0
            continue
        # The posterior score uses the observed prediction and its calibrated
        # standard-error scale; the common context vector is already in means.
        sampled[action.action_id] = float(rng.normal(
            means[action.action_id], uncertainty[action.action_id],
        ))
    return _select(decision_id=decision_id, algorithm="LINEAR_THOMPSON", scores=sampled,
                   means=means, uncertainty=uncertainty, support=support,
                   model_hash=model_hash, config=config)


def select_with_confidence_abstention(
    *, decision_id: str, actions: tuple[ActionFeatures, ...],
    history: tuple[LoggedReward, ...], config: LinearSelectionConfig,
    algorithm: str = "LINEAR_UCB",
) -> ConfidenceAbstainingSelection:
    """Abstain to CASH when top-arm intervals overlap or do not clear CASH confidence.

    The interval half-width is ``config.confidence_scale * posterior_standard_error``.
    A statistical tie is treated as unresolved; the method never picks an arbitrary
    winner from overlapping top-arm intervals. When separated, the underlying frozen
    UCB or Thompson decision and its logged behavior distribution are retained.
    """
    if algorithm == "LINEAR_UCB":
        base = select_linear_ucb(decision_id=decision_id, actions=actions,
                                 history=history, config=config)
    elif algorithm == "LINEAR_THOMPSON":
        base = select_linear_thompson(decision_id=decision_id, actions=actions,
                                      history=history, config=config)
    else:
        raise ContextualSelectionError("confidence abstention algorithm must be LINEAR_UCB or LINEAR_THOMPSON")
    means = base.estimated_mean_bps
    uncertainty = base.uncertainty_bps
    intervals = {
        action.action_id: (
            means[action.action_id] - config.confidence_scale * uncertainty[action.action_id],
            means[action.action_id] + config.confidence_scale * uncertainty[action.action_id],
        ) for action in actions
    }
    arms = sorted((action.action_id for action in actions if action.action_id != "CASH"),
                  key=lambda action_id: (-means[action_id], action_id))
    reason: str | None = None
    if arms:
        best = arms[0]
        best_lower = intervals[best][0]
        if best_lower <= intervals["CASH"][1]:
            reason = "TOP_ARM_OVERLAPS_CASH_CONFIDENCE"
        elif len(arms) > 1 and any(intervals[arm][1] >= best_lower for arm in arms[1:]):
            reason = "TOP_ARM_CONFIDENCE_INTERVALS_OVERLAP"

    abstained = reason is not None
    if abstained:
        selected_action = "CASH"
        probabilities = {action.action_id: float(action.action_id == "CASH") for action in actions}
    else:
        selected_action = base.selected_action
        probabilities = dict(base.behavior_probabilities)
    body = {
        "decision_id": decision_id, "base_decision_sha256": base.decision_sha256,
        "algorithm": algorithm, "selected_action": selected_action,
        "behavior_probabilities": probabilities, "action_intervals_bps": intervals,
        "confidence_abstained": abstained, "abstention_reason": reason,
    }
    digest = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    return ConfidenceAbstainingSelection(
        algorithm, selected_action, MappingProxyType(probabilities),
        MappingProxyType(intervals), abstained, reason, base.model_sha256, digest,
    )


__all__ = [
    "ActionFeatures", "ConfidenceAbstainingSelection", "ContextualSelection", "ContextualSelectionError",
    "LinearSelectionConfig", "LoggedReward", "select_linear_thompson", "select_linear_ucb",
    "select_with_confidence_abstention",
]
