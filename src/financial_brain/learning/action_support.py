"""Action-conditioned occupancy and nearest-neighbor OOD support diagnostics."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np
from types import MappingProxyType
from collections.abc import Mapping

from .behavior_cloning import _flatten
from .trajectory import Transition, TransitionEvidence, TransitionRewardEligibility


class ActionSupportError(ValueError):
    """Invalid logged support corpus or out-of-distribution query."""


@dataclass(frozen=True, slots=True)
class ActionSupportResult:
    action: str
    observed_action_count: int
    action_occupancy_fraction: float
    nearest_neighbor_distance: float | None
    calibrated_distance_limit: float | None
    in_distribution: bool
    reason: str
    receipt_sha256: str


@dataclass(frozen=True, slots=True)
class StateActionSupportModel:
    feature_names: tuple[str, ...]
    action_counts: Mapping[str, int]
    action_features: Mapping[str, tuple[tuple[float, ...], ...]]
    distance_limits: Mapping[str, float]
    feature_means: Mapping[str, float]
    feature_scales: Mapping[str, float]
    k_neighbors: int
    minimum_action_samples: int
    distance_quantile: float
    training_manifest_sha256: str
    dataset_as_of: date

    def assess(self, state: Mapping[str, Any], action: str, *,
               eligible_actions: tuple[str, ...]) -> ActionSupportResult:
        if not isinstance(action, str) or not action.strip():
            raise ActionSupportError("query action is required")
        if not isinstance(eligible_actions, tuple) or action not in eligible_actions:
            raise ActionSupportError("query action is outside decision-time feasible support")
        features = _flatten(state)
        if tuple(sorted(features)) != self.feature_names:
            raise ActionSupportError("query state feature schema differs from frozen support model")
        count = self.action_counts.get(action, 0)
        total = sum(self.action_counts.values())
        occupancy = count / total if total else 0.0
        reference = self.action_features.get(action, ())
        limit = self.distance_limits.get(action)
        distance: float | None = None
        if len(reference) >= self.minimum_action_samples and limit is not None:
            matrix = np.asarray(reference, dtype=np.float64)
            query = np.asarray([(features[name] - self.feature_means[name]) / self.feature_scales[name]
                            for name in self.feature_names], dtype=np.float64)
            distances = np.sqrt(np.sum((matrix - query) ** 2, axis=1))
            nearest = np.sort(distances)[:self.k_neighbors]
            distance = float(np.mean(nearest))
        if count == 0:
            supported, reason = False, "ACTION_NEVER_OBSERVED"
        elif count < self.minimum_action_samples or limit is None:
            supported, reason = False, "INSUFFICIENT_ACTION_SUPPORT"
        elif distance is None:
            supported, reason = False, "DISTANCE_UNAVAILABLE"
        elif distance > limit:
            supported, reason = False, "STATE_ACTION_OUT_OF_DISTRIBUTION"
        else:
            supported, reason = True, "WITHIN_CALIBRATED_LOGGED_SUPPORT"
        body = {
            "schema": "fb.learning.state_action_support.v1",
            "training_manifest_sha256": self.training_manifest_sha256,
            "action": action, "eligible_actions": eligible_actions,
            "features": {name: features[name] for name in self.feature_names},
            "observed_action_count": count, "occupancy_fraction": occupancy,
            "nearest_neighbor_distance": distance, "calibrated_distance_limit": limit,
            "in_distribution": supported, "reason": reason,
        }
        digest = hashlib.sha256(json.dumps(
            body, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode()).hexdigest()
        return ActionSupportResult(action, count, occupancy, distance, limit,
                                  supported, reason, digest)


def _quantile(values: list[float], probability: float) -> float:
    ordered = sorted(values)
    location = (len(ordered) - 1) * probability
    low, high = math.floor(location), math.ceil(location)
    if low == high:
        return ordered[low]
    return ordered[low] * (high - location) + ordered[high] * (location - low)


def fit_state_action_support(
    transitions: tuple[Transition, ...], *,
    reward_eligibility: tuple[TransitionRewardEligibility, ...],
    dataset_as_of: date, k_neighbors: int = 3,
    minimum_action_samples: int = 5, distance_quantile: float = 0.95,
) -> StateActionSupportModel:
    """Fit per-action LOO distance limits from mature, authorized logged actions."""
    if not isinstance(transitions, tuple) or len(transitions) < 6 or any(
        not isinstance(row, Transition) for row in transitions
    ):
        raise ActionSupportError("at least six typed logged transitions are required")
    if not isinstance(reward_eligibility, tuple) or any(
        not isinstance(row, TransitionRewardEligibility) for row in reward_eligibility
    ):
        raise ActionSupportError("typed point-in-time rights/quote eligibility receipts are required")
    if (not isinstance(dataset_as_of, date) or type(k_neighbors) is not int or k_neighbors < 1
            or type(minimum_action_samples) is not int or minimum_action_samples < k_neighbors + 2
            or not math.isfinite(distance_quantile) or not 0.5 <= distance_quantile < 1):
        raise ActionSupportError("as-of date and support calibration parameters are invalid")
    if len({row.decision_id for row in transitions}) != len(transitions):
        raise ActionSupportError("logged decisions must be unique")
    receipts = {row.decision_id: row for row in reward_eligibility}
    if len(receipts) != len(reward_eligibility) or set(receipts) != {row.decision_id for row in transitions}:
        raise ActionSupportError("every support row needs exactly one eligibility receipt")
    grouped: dict[str, list[dict[str, float]]] = {}
    all_features: list[dict[str, float]] = []
    for row in transitions:
        receipt = receipts[row.decision_id]
        if receipt.transition_sha256 != row.row_sha256 or not receipt.eligible:
            raise ActionSupportError("support row is not bound to eligible rights/quote evidence")
        if row.reward is None or row.reward_matured_at is None or row.reward_matured_at.date() > dataset_as_of:
            raise ActionSupportError("support calibration requires a mature outcome by dataset cutoff")
        if row.evidence in {TransitionEvidence.SYNTHETIC_STRESS,
                            TransitionEvidence.DETERMINISTIC_FIXTURE}:
            raise ActionSupportError("synthetic or fixture actions cannot calibrate logged support")
        if row.chosen_action not in row.eligible_actions:
            raise ActionSupportError("chosen action is outside its logged feasible support")
        values = _flatten(row.state)
        all_features.append(values)
        grouped.setdefault(row.chosen_action, []).append(values)
    schemas = {tuple(sorted(row)) for row in all_features}
    if len(schemas) != 1:
        raise ActionSupportError("support states must share one frozen numeric feature schema")
    feature_names = next(iter(schemas))
    counts = {action: len(rows) for action, rows in sorted(grouped.items())}
    feature_means = {name: float(np.mean([row[name] for row in all_features]))
                     for name in feature_names}
    feature_scales = {name: float(np.std([row[name] for row in all_features])) or 1.0
                      for name in feature_names}
    points: dict[str, tuple[tuple[float, ...], ...]] = {}
    limits: dict[str, float] = {}
    for action, rows in grouped.items():
        points[action] = tuple(tuple((row[name] - feature_means[name]) / feature_scales[name]
                                     for name in feature_names) for row in rows)
        if len(rows) < minimum_action_samples:
            continue
        matrix = np.asarray(points[action], dtype=np.float64)
        loo: list[float] = []
        for index, point in enumerate(matrix):
            distances = np.sqrt(np.sum((matrix - point) ** 2, axis=1))
            neighbors = np.sort(np.delete(distances, index))[:k_neighbors]
            loo.append(float(np.mean(neighbors)))
        limits[action] = _quantile(loo, distance_quantile)
    manifest = {
        "schema": "fb.learning.state_action_support_training.v1",
        "as_of": dataset_as_of.isoformat(), "feature_names": feature_names,
        "k_neighbors": k_neighbors, "minimum_action_samples": minimum_action_samples,
        "distance_quantile": distance_quantile,
        "feature_means": feature_means, "feature_scales": feature_scales,
        "action_counts": counts,
        "transition_hashes": sorted(row.row_sha256 for row in transitions),
        "eligibility_hashes": sorted(row.report_sha256 for row in reward_eligibility),
    }
    digest = hashlib.sha256(json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return StateActionSupportModel(
        feature_names, MappingProxyType(counts), MappingProxyType(points),
        MappingProxyType(limits), MappingProxyType(feature_means), MappingProxyType(feature_scales),
        k_neighbors, minimum_action_samples,
        distance_quantile, digest, dataset_as_of,
    )


__all__ = ["ActionSupportError", "ActionSupportResult", "StateActionSupportModel",
           "fit_state_action_support"]
