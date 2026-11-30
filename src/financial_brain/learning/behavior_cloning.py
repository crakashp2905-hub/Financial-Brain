"""Strictly gated linear and MLP behavior-cloning baselines for logged actions."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from types import MappingProxyType
from datetime import date
from collections.abc import Mapping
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
    training_transition_hashes: tuple[str, ...]
    training_episode_ids: tuple[str, ...]
    training_feature_min: Mapping[str, float]
    training_feature_max: Mapping[str, float]

    def predict(self, state: Mapping[str, Any], *, eligible_actions: tuple[str, ...],
                model: str = "linear") -> ClonedAction:
        """Predict only within decision-time feasible support; otherwise abstain."""
        if model not in {"linear", "mlp"}:
            raise BehaviorCloningError("model must be linear or mlp")
        if not isinstance(eligible_actions, tuple) or not eligible_actions or any(
            not isinstance(action, str) or not action.strip() for action in eligible_actions
        ) or len(set(eligible_actions)) != len(eligible_actions):
            raise BehaviorCloningError("unique nonempty decision-time action support is required")
        if not isinstance(state, Mapping):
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
    if not isinstance(value, Mapping):
        raise BehaviorCloningError("state features must be a flat or nested mapping")
    for key, item in value.items():
        if not isinstance(key, str) or not key.strip():
            raise BehaviorCloningError("feature names must be nonempty strings")
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(item, Mapping):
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
    feature_min = {name: min(row[name] for row in feature_rows) for name in feature_names}
    feature_max = {name: max(row[name] for row in feature_rows) for name in feature_names}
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
        tuple(sorted(row.row_sha256 for row in transitions)),
        tuple(sorted({row.episode.episode_id for row in transitions})),
        MappingProxyType(feature_min), MappingProxyType(feature_max),
    )


@dataclass(frozen=True, slots=True)
class BehaviorCloningValidation:
    model: str
    holdout_row_count: int
    action_agreement: float
    multiclass_brier_score: float | None
    expected_calibration_error: float | None
    state_coverage_fraction: float
    action_change_rate_proxy: float
    trade_action_rate: float
    logged_behavior_reward_sum: float
    policy_economic_performance: str
    report_sha256: str


def evaluate_behavior_cloner(
    models: BehaviorCloningModels,
    transitions: tuple[Transition, ...], *,
    reward_eligibility: tuple[TransitionRewardEligibility, ...],
    evaluation_as_of: date, model: str = "linear", calibration_bins: int = 10,
) -> BehaviorCloningValidation:
    """Evaluate imitation only on rights-cleared episodes unseen during training.

    Calibration scores are restricted to target actions represented by the fitted
    classifier. State coverage is the fraction of rows inside every training-feature
    min/max bound. Action changes and trade-action incidence are proxies, not shares
    traded or turnover. Since each transition reward is observed only for its logged
    action, this report explicitly refuses to claim candidate-policy economics.
    """
    if not isinstance(models, BehaviorCloningModels):
        raise BehaviorCloningError("typed frozen behavior-cloning models are required")
    if model not in {"linear", "mlp"}:
        raise BehaviorCloningError("model must be linear or mlp")
    if type(calibration_bins) is not int or not 2 <= calibration_bins <= 100:
        raise BehaviorCloningError("calibration bins must be an integer in [2, 100]")
    if not isinstance(evaluation_as_of, date) or evaluation_as_of < models.dataset_as_of:
        raise BehaviorCloningError("evaluation cutoff must be on/after frozen model training cutoff")
    if not isinstance(transitions, tuple) or not transitions or any(
        not isinstance(row, Transition) for row in transitions
    ):
        raise BehaviorCloningError("typed holdout transitions are required")
    receipts = {row.decision_id: row for row in reward_eligibility}
    if (len(receipts) != len(reward_eligibility)
            or set(receipts) != {row.decision_id for row in transitions}):
        raise BehaviorCloningError("every holdout decision needs exactly one eligibility receipt")
    train_hashes = set(models.training_transition_hashes)
    train_episodes = set(models.training_episode_ids)
    if any(row.row_sha256 in train_hashes or row.episode.episode_id in train_episodes
           for row in transitions):
        raise BehaviorCloningError("validation must use episodes unseen during model fitting")
    if len({row.decision_id for row in transitions}) != len(transitions):
        raise BehaviorCloningError("holdout decision IDs must be unique")

    ordered = tuple(sorted(transitions, key=lambda row: (
        row.episode.episode_id, row.action_decision_ts, row.decision_id,
    )))
    correct = 0
    brier: list[float] = []
    confidences: list[tuple[float, bool]] = []
    covered = 0
    logged_reward = 0.0
    predictions: list[tuple[str, str, bool]] = []
    classes = models.training_actions
    class_set = set(classes)
    for row in ordered:
        receipt = receipts[row.decision_id]
        if receipt.transition_sha256 != row.row_sha256 or not receipt.eligible:
            raise BehaviorCloningError("holdout row is not bound to an eligible rights/quote receipt")
        if (row.reward is None or row.reward_matured_at is None
                or row.reward_matured_at.date() > evaluation_as_of):
            raise BehaviorCloningError("holdout reward must be resolved by the frozen model cutoff")
        if row.evidence in {TransitionEvidence.SYNTHETIC_STRESS,
                            TransitionEvidence.DETERMINISTIC_FIXTURE}:
            raise BehaviorCloningError("synthetic or fixture transitions cannot validate cloning")
        if row.chosen_action not in row.eligible_actions:
            raise BehaviorCloningError("holdout logged action is outside its feasible support")
        state = _flatten(row.state)
        if tuple(sorted(state)) != models.feature_names:
            raise BehaviorCloningError("holdout feature schema differs from frozen training schema")
        inside = all(models.training_feature_min[name] <= state[name] <= models.training_feature_max[name]
                     for name in models.feature_names)
        covered += int(inside)
        prediction = models.predict(row.state, eligible_actions=row.eligible_actions, model=model)
        matched = prediction.action == row.chosen_action
        correct += int(matched)
        logged_reward += float(row.reward)
        predictions.append((row.episode.episode_id, prediction.action, prediction.action in {
            "ENTER", "REDUCE", "EXIT",
        }))
        if row.chosen_action in class_set and prediction.probabilities:
            score = sum((prediction.probabilities.get(action, 0.0)
                         - float(action == row.chosen_action)) ** 2 for action in classes)
            brier.append(score)
            confidence = prediction.probabilities.get(prediction.action, 0.0)
            confidences.append((confidence, matched))

    counts = [0] * calibration_bins
    confidence_sums = [0.0] * calibration_bins
    accuracy_sums = [0.0] * calibration_bins
    for confidence, matched in confidences:
        index = min(int(confidence * calibration_bins), calibration_bins - 1)
        counts[index] += 1
        confidence_sums[index] += confidence
        accuracy_sums[index] += float(matched)
    ece = None
    if confidences:
        ece = sum((count / len(confidences)) * abs(
            confidence_sums[index] / count - accuracy_sums[index] / count,
        ) for index, count in enumerate(counts) if count)
    adjacent = [(left, right) for left, right in zip(predictions, predictions[1:], strict=False)
                if left[0] == right[0]]
    changed = sum(left[1] != right[1] for left, right in adjacent)
    denominator = len(adjacent)
    mean_agreement = correct / len(ordered)
    state_coverage = covered / len(ordered)
    trade_rate = sum(row[2] for row in predictions) / len(predictions)
    report_body = {
        "schema": "fb.learning.behavior_cloning_validation.v1",
        "model": model, "evaluation_as_of": evaluation_as_of.isoformat(),
        "training_manifest_sha256": models.training_manifest_sha256,
        "holdout_hashes": sorted(row.row_sha256 for row in ordered),
        "holdout_eligibility_hashes": sorted(row.report_sha256 for row in reward_eligibility),
        "holdout_row_count": len(ordered), "action_agreement": mean_agreement,
        "multiclass_brier_score": sum(brier) / len(brier) if brier else None,
        "expected_calibration_error": ece, "state_coverage_fraction": state_coverage,
        "action_change_rate_proxy": changed / denominator if denominator else 0.0,
        "trade_action_rate": trade_rate, "logged_behavior_reward_sum": logged_reward,
        "policy_economic_performance": "NOT_IDENTIFIED_NO_COUNTERFACTUAL_ACTION_OUTCOMES",
        "calibration_bin_counts": counts,
    }
    digest = hashlib.sha256(json.dumps(
        report_body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return BehaviorCloningValidation(
        model, len(ordered), mean_agreement,
        sum(brier) / len(brier) if brier else None, ece, state_coverage,
        changed / denominator if denominator else 0.0, trade_rate, logged_reward,
        "NOT_IDENTIFIED_NO_COUNTERFACTUAL_ACTION_OUTCOMES", digest,
    )


__all__ = ["BehaviorCloningError", "BehaviorCloningModels", "BehaviorCloningValidation",
           "ClonedAction", "evaluate_behavior_cloner", "fit_behavior_cloners"]
