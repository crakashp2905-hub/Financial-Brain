"""Strictly gated linear and MLP behavior-cloning baselines for logged actions."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np
from sklearn.neural_network import MLPClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LogisticRegression

from .trajectory import (
    Transition, TransitionEvidence, TransitionRewardEligibility,
)


class BehaviorCloningError(ValueError):
    """Behavior-cloning data or inference violates its logged support contract."""


@dataclass(frozen=True, slots=True)
class ClonedAction:
    action: str
    probabilities: dict[str, float]
    supported_actions: tuple[str, ...]
    abstained: bool


@dataclass(frozen=True, slots=True)
class BehaviorCloningModels:
    linear: Any
    mlp: Any
    feature_names: tuple[str, ...]
    training_actions: tuple[str, ...]
    training_row_count: int
    training_episode_count: int
    training_manifest_sha256: str
    dataset_as_of: date

    def predict(self, state: dict[str, Any], *, eligible_actions: tuple[str, ...],
                model: str = "linear") -> ClonedAction:
        """Predict only within decision-time feasible support; otherwise abstain."""
        if model not in {"linear", "mlp"}:
            raise BehaviorCloningError("model must be linear or mlp")
        if not isinstance(eligible_actions, tuple) or not eligible_actions or any(
            not isinstance(action, str) or not action.strip() for action in eligible_actions
        ) or len(set(eligible_actions)) != len(eligible_actions):
            raise BehaviorCloningError("unique nonempty decision-time action support is required")
        if not isinstance(state, dict):
            raise BehaviorCloningError("inference state must be a numeric mapping")
        features = _flatten(state)
        if set(features) != set(self.feature_names):
            raise BehaviorCloningError("inference feature schema differs from frozen training schema")
        estimator = self.linear if model == "linear" else self.mlp
        action_support = tuple(sorted(set(eligible_actions) & set(self.training_actions)))
        if not action_support:
            fallback = next((action for action in ("NO_TRADE", "CASH", "HOLD")
                             if action in eligible_actions), None)
            if fallback is None:
                return ClonedAction("ABSTAIN", {}, (), True)
            return ClonedAction(fallback, {fallback: 1.0}, (fallback,), True)
        matrix = np.asarray([[features[name] for name in self.feature_names]], dtype=np.float64)
        raw = estimator.predict_proba(matrix)[0]
        class_index = {str(action): index for index, action in enumerate(estimator.classes_)}
        allowed = {action: float(raw[class_index[action]]) for action in action_support
                   if action in class_index}
        total = sum(allowed.values())
        if not math.isfinite(total) or total <= 0:
            fallback = next((action for action in ("NO_TRADE", "CASH", "HOLD")
                             if action in eligible_actions), None)
            return (ClonedAction(fallback, {fallback: 1.0}, (fallback,), True)
                    if fallback else ClonedAction("ABSTAIN", {}, action_support, True))
        probabilities = {action: value / total for action, value in sorted(allowed.items())}
        action = min(probabilities, key=lambda item: (-probabilities[item], item))
        return ClonedAction(action, probabilities, action_support, False)


def _flatten(value: Any, prefix: str = "") -> dict[str, float]:
    result: dict[str, float] = {}
    if not isinstance(value, dict) and not hasattr(value, "items"):
        raise BehaviorCloningError("state features must be a flat or nested mapping")
    for key, item in value.items():
        if not isinstance(key, str) or not key.strip():
            raise BehaviorCloningError("feature names must be nonempty strings")
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(item, dict) or hasattr(item, "items"):
            nested = _flatten(item, name)
            if set(result) & set(nested):
                raise BehaviorCloningError("flattened state feature names must be unique")
            result.update(nested)
        else:
            if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
                raise BehaviorCloningError("every state feature must be a finite numeric value")
            result[name] = float(item)
    if not result:
        raise BehaviorCloningError("state contains no numeric features")
    return result


def fit_behavior_cloners(
    transitions: tuple[Transition, ...], *,
    reward_eligibility: tuple[TransitionRewardEligibility, ...],
    dataset_as_of: date, random_state: int = 2026,
) -> BehaviorCloningModels:
    """Fit linear-softmax and MLP classifiers on rights-eligible logged actions.

    Every training decision must have a matching point-in-time reward/data-rights
    receipt, a matured outcome, a numeric state, and an action inside that row's
    logged feasible support. Synthetic and deterministic fixture labels are excluded.
    This fits behavioral agreement only; it does not estimate counterfactual alpha.
    """
    if not isinstance(transitions, tuple) or len(transitions) < 6 or any(
        not isinstance(row, Transition) for row in transitions
    ):
        raise BehaviorCloningError("at least six typed logged transitions are required")
    if not isinstance(reward_eligibility, tuple) or any(
        not isinstance(row, TransitionRewardEligibility) for row in reward_eligibility
    ):
        raise BehaviorCloningError("typed point-in-time reward/data-rights receipts are required")
    if not isinstance(dataset_as_of, date) or type(random_state) is not int:
        raise BehaviorCloningError("dataset as-of date and deterministic integer seed are required")
    if len({row.decision_id for row in transitions}) != len(transitions):
        raise BehaviorCloningError("logged decision IDs must be unique")
    receipts = {row.decision_id: row for row in reward_eligibility}
    if len(receipts) != len(reward_eligibility) or set(receipts) != {row.decision_id for row in transitions}:
        raise BehaviorCloningError("every training row needs exactly one eligibility receipt")
    feature_rows: list[dict[str, float]] = []
    labels: list[str] = []
    for row in transitions:
        receipt = receipts[row.decision_id]
        if receipt.transition_sha256 != row.row_sha256 or not receipt.eligible:
            raise BehaviorCloningError("training row is not bound to an eligible rights/quote receipt")
        if row.reward is None or row.reward_matured_at is None:
            raise BehaviorCloningError("only mature outcomes may enter the training snapshot")
        if row.reward_matured_at.date() > dataset_as_of:
            raise BehaviorCloningError("dataset cutoff precedes a training outcome's maturity")
        if row.evidence in {TransitionEvidence.SYNTHETIC_STRESS, TransitionEvidence.DETERMINISTIC_FIXTURE}:
            raise BehaviorCloningError("synthetic and deterministic fixture actions cannot train behavior clones")
        if row.chosen_action not in row.eligible_actions:
            raise BehaviorCloningError("logged chosen action is outside recorded feasible support")
        feature_rows.append(_flatten(row.state))
        labels.append(row.chosen_action)
    schemas = {tuple(sorted(features)) for features in feature_rows}
    if len(schemas) != 1:
        raise BehaviorCloningError("all training states must share a frozen feature schema")
    classes = tuple(sorted(set(labels)))
    if len(classes) < 2:
        raise BehaviorCloningError("behavior cloning needs at least two observed feasible actions")
    feature_names = next(iter(schemas))
    matrix = np.asarray([[row[name] for name in feature_names] for row in feature_rows], dtype=np.float64)
    target = np.asarray(labels, dtype=str)
    linear = make_pipeline(StandardScaler(), LogisticRegression(
        max_iter=1000, random_state=random_state, solver="lbfgs",
    ))
    mlp = make_pipeline(StandardScaler(), MLPClassifier(
        hidden_layer_sizes=(32, 16), activation="relu", solver="lbfgs",
        alpha=1e-3, max_iter=500, random_state=random_state,
    ))
    linear.fit(matrix, target)
    mlp.fit(matrix, target)
    manifest = {
        "schema": "fb.learning.behavior_cloning_training.v1",
        "as_of": dataset_as_of.isoformat(), "seed": random_state,
        "feature_names": feature_names,
        "transition_hashes": sorted(row.row_sha256 for row in transitions),
        "eligibility_hashes": sorted(row.report_sha256 for row in reward_eligibility),
        "training_policy_versions": sorted({row.episode.behavior_policy_version for row in transitions}),
        "model_parameters": {
            "linear": {"estimator": "StandardScaler+LogisticRegression", "solver": "lbfgs", "max_iter": 1000},
            "mlp": {"estimator": "StandardScaler+MLPClassifier", "hidden_layer_sizes": [32, 16],
                     "activation": "relu", "solver": "lbfgs", "alpha": 1e-3, "max_iter": 500},
        },
    }
    digest = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return BehaviorCloningModels(
        linear, mlp, feature_names, classes, len(transitions),
        len({row.episode.episode_id for row in transitions}), digest, dataset_as_of,
    )


__all__ = ["BehaviorCloningError", "BehaviorCloningModels", "ClonedAction", "fit_behavior_cloners"]
