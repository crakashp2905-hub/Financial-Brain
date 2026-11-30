"""Point-in-time source-vs-transform novelty and out-of-sample marginal-information test."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from financial_brain.research.strategy_source_families import StrategySourceFamily


class InformationNoveltyError(ValueError):
    """Novelty lineage or evaluation evidence is invalid."""


class NoveltyKind(StrEnum):
    DUPLICATE_FEATURE = "DUPLICATE_FEATURE"
    NEW_TRANSFORM_SAME_SOURCE = "NEW_TRANSFORM_SAME_SOURCE"
    NEW_INFORMATION_SOURCE = "NEW_INFORMATION_SOURCE"


class MarginalInformationStatus(StrEnum):
    EXISTS = "EXISTS"
    NOT_DETECTED = "NOT_DETECTED"
    INCONCLUSIVE = "INCONCLUSIVE"


def _sha(value: str, name: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise InformationNoveltyError(f"{name} must be lowercase SHA-256")


def _aware(value: datetime, name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise InformationNoveltyError(f"{name} must be timezone-aware")


def _finite(value: float, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise InformationNoveltyError(f"{name} must be finite")


@dataclass(frozen=True, slots=True)
class FeatureInformationLineage:
    feature_id: str
    source_family: StrategySourceFamily
    source_manifest_sha256: str
    transform_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.feature_id, str) or not self.feature_id.strip():
            raise InformationNoveltyError("feature ID is required")
        if not isinstance(self.source_family, StrategySourceFamily):
            raise InformationNoveltyError("source family must be canonical and typed")
        _sha(self.source_manifest_sha256, "source manifest hash")
        _sha(self.transform_sha256, "feature transform hash")


def classify_feature_novelty(
    candidate: FeatureInformationLineage,
    incumbent: tuple[FeatureInformationLineage, ...],
) -> NoveltyKind:
    """Distinguish new raw source evidence from another transform of the same manifest."""
    if not isinstance(candidate, FeatureInformationLineage) or not isinstance(incumbent, tuple):
        raise InformationNoveltyError("novelty classification requires typed immutable lineage")
    if any(not isinstance(row, FeatureInformationLineage) for row in incumbent):
        raise InformationNoveltyError("incumbent lineage must be typed")
    same_source = [row for row in incumbent
                   if row.source_manifest_sha256 == candidate.source_manifest_sha256]
    if not same_source:
        return NoveltyKind.NEW_INFORMATION_SOURCE
    if any(row.transform_sha256 == candidate.transform_sha256 for row in same_source):
        return NoveltyKind.DUPLICATE_FEATURE
    return NoveltyKind.NEW_TRANSFORM_SAME_SOURCE


@dataclass(frozen=True, slots=True)
class FoldPrediction:
    fold_id: str
    model_trained_through: datetime
    decision_at: datetime
    feature_available_at: datetime
    outcome_at: datetime
    actual: float
    incumbent_prediction: float
    candidate_prediction: float

    def __post_init__(self) -> None:
        if not isinstance(self.fold_id, str) or not self.fold_id.strip():
            raise InformationNoveltyError("fold ID is required")
        for timestamp, name in ((self.model_trained_through, "model training cutoff"),
                                (self.decision_at, "decision time"),
                                (self.feature_available_at, "feature availability time"),
                                (self.outcome_at, "outcome time")):
            _aware(timestamp, name)
        if not self.model_trained_through < self.decision_at < self.outcome_at:
            raise InformationNoveltyError("fold prediction must be strictly out of sample")
        if self.feature_available_at > self.decision_at:
            raise InformationNoveltyError("candidate feature was unavailable at decision time")
        for number, name in ((self.actual, "actual"),
                             (self.incumbent_prediction, "incumbent prediction"),
                             (self.candidate_prediction, "candidate prediction")):
            _finite(number, name)


@dataclass(frozen=True, slots=True)
class MarginalInformationReport:
    novelty_kind: NoveltyKind
    status: MarginalInformationStatus
    observations: int
    folds: int
    mean_squared_error_gain: float
    standard_error: float
    confidence_interval_95: tuple[float, float]
    material_gain_threshold: float
    evidence_sha256: str
    report_sha256: str

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.strategy_marginal_information.v1",
            "novelty_kind": self.novelty_kind.value,
            "status": self.status.value,
            "observations": self.observations,
            "folds": self.folds,
            "mean_squared_error_gain": self.mean_squared_error_gain,
            "standard_error": self.standard_error,
            "confidence_interval_95": list(self.confidence_interval_95),
            "material_gain_threshold": self.material_gain_threshold,
            "evidence_sha256": self.evidence_sha256,
        }

    def verify_hash(self) -> bool:
        payload = json.dumps(self.body(), sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(payload.encode()).hexdigest() == self.report_sha256


def _newey_west_se(values: tuple[float, ...]) -> float:
    """Newey-West standard error for the mean with a deterministic short lag rule."""
    count = len(values)
    mean = math.fsum(values) / count
    centered = tuple(value - mean for value in values)
    lag_count = min(5, max(0, count // 4))
    long_run_variance = math.fsum(value * value for value in centered) / count
    for lag in range(1, lag_count + 1):
        covariance = math.fsum(centered[index] * centered[index - lag]
                               for index in range(lag, count)) / count
        weight = 1 - lag / (lag_count + 1)
        long_run_variance += 2 * weight * covariance
    return math.sqrt(max(0.0, long_run_variance) / count)


def evaluate_marginal_information(
    *,
    candidate: FeatureInformationLineage,
    incumbent_features: tuple[FeatureInformationLineage, ...],
    predictions: tuple[FoldPrediction, ...],
    outcome_manifest_sha256: str,
    incumbent_model_sha256: str,
    candidate_model_sha256: str,
    evaluation_protocol_sha256: str,
    minimum_observations: int = 30,
    minimum_material_gain: float = 0.0,
) -> MarginalInformationReport:
    """Compare frozen incumbent/candidate forecasts on chronological held-out folds.

    Positive squared-error gain favours the candidate. The reported Newey-West interval is
    an uncertainty summary; ``EXISTS`` requires its lower bound to exceed the preregistered
    materiality threshold. An upper bound below the threshold is ``NOT_DETECTED``; all
    other cases, including insufficient evidence, are ``INCONCLUSIVE``.
    """
    for value, name in ((outcome_manifest_sha256, "outcome manifest hash"),
                        (incumbent_model_sha256, "incumbent model hash"),
                        (candidate_model_sha256, "candidate model hash"),
                        (evaluation_protocol_sha256, "evaluation protocol hash")):
        _sha(value, name)
    if type(minimum_observations) is not int or minimum_observations < 3:
        raise InformationNoveltyError("minimum observations must be an integer of at least three")
    _finite(minimum_material_gain, "minimum material information gain")
    if minimum_material_gain < 0:
        raise InformationNoveltyError("material gain threshold cannot be negative")
    if not isinstance(predictions, tuple) or any(not isinstance(row, FoldPrediction) for row in predictions):
        raise InformationNoveltyError("predictions must be an immutable tuple of typed fold rows")
    if len(predictions) < 2 or any(left.decision_at >= right.decision_at
                                  for left, right in zip(predictions, predictions[1:])):
        raise InformationNoveltyError("predictions must be chronologically ordered and non-empty")
    ordered_folds: list[str] = []
    for row in predictions:
        if not ordered_folds or ordered_folds[-1] != row.fold_id:
            if row.fold_id in ordered_folds:
                raise InformationNoveltyError("fold rows must be contiguous and ordered")
            ordered_folds.append(row.fold_id)
    fold_ids = tuple(ordered_folds)
    if len(fold_ids) < 2:
        raise InformationNoveltyError("marginal information requires at least two held-out folds")
    novelty = classify_feature_novelty(candidate, incumbent_features)
    gains = tuple((row.actual - row.incumbent_prediction) ** 2
                  - (row.actual - row.candidate_prediction) ** 2 for row in predictions)
    mean = math.fsum(gains) / len(gains)
    standard_error = _newey_west_se(gains)
    lower, upper = mean - 1.96 * standard_error, mean + 1.96 * standard_error
    if len(gains) < minimum_observations:
        decision = MarginalInformationStatus.INCONCLUSIVE
    elif lower > minimum_material_gain:
        decision = MarginalInformationStatus.EXISTS
    elif upper <= minimum_material_gain:
        decision = MarginalInformationStatus.NOT_DETECTED
    else:
        decision = MarginalInformationStatus.INCONCLUSIVE
    evidence_body = {
        "outcome_manifest_sha256": outcome_manifest_sha256,
        "incumbent_model_sha256": incumbent_model_sha256,
        "candidate_model_sha256": candidate_model_sha256,
        "evaluation_protocol_sha256": evaluation_protocol_sha256,
        "predictions": [{
            "fold_id": row.fold_id,
            "model_trained_through": row.model_trained_through.isoformat(),
            "decision_at": row.decision_at.isoformat(),
            "feature_available_at": row.feature_available_at.isoformat(),
            "outcome_at": row.outcome_at.isoformat(),
            "actual": row.actual,
            "incumbent_prediction": row.incumbent_prediction,
            "candidate_prediction": row.candidate_prediction,
        } for row in predictions],
    }
    evidence_sha = hashlib.sha256(json.dumps(evidence_body, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    report = MarginalInformationReport(novelty, decision, len(gains), len(fold_ids), mean,
        standard_error, (lower, upper), minimum_material_gain, evidence_sha, "")
    report_sha = hashlib.sha256(json.dumps(report.body(), sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return MarginalInformationReport(novelty, decision, len(gains), len(fold_ids), mean,
        standard_error, (lower, upper), minimum_material_gain, evidence_sha, report_sha)


__all__ = ["FeatureInformationLineage", "FoldPrediction", "InformationNoveltyError",
           "MarginalInformationReport", "MarginalInformationStatus", "NoveltyKind",
           "classify_feature_novelty", "evaluate_marginal_information"]
