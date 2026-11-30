"""Evidence-based redundant-filter and effective-economic-idea diagnostics."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime

from financial_brain.research.strategy_grammar import StrategyGrammar, TransformKind
from financial_brain.research.strategy_identity import semantic_strategy_sha256
from financial_brain.research.strategy_interpreter import FeaturePoint

MAX_TRANSFORMS = 64
MAX_HISTORY_ROWS = 10_000
MAX_PAIRWISE_WORK = 2_016
MOMENTUM_FILTER_KINDS = frozenset({
    TransformKind.PERCENT_CHANGE, TransformKind.ROLLING_RANK, TransformKind.DECILE,
    TransformKind.ZSCORE, TransformKind.LAG,
})


class RedundancyAnalysisError(ValueError):
    """Feature evidence is incomplete, misaligned, future-dated, or outside bounded work."""


def _sha(value: str) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdef" for char in value)


@dataclass(frozen=True, slots=True)
class FeatureSeries:
    feature_id: str
    points: tuple[FeaturePoint, ...]
    source_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.feature_id, str) or not self.feature_id.strip():
            raise RedundancyAnalysisError("feature series needs an output ID")
        if not _sha(self.source_sha256):
            raise RedundancyAnalysisError("feature series needs a source manifest SHA-256")
        if not isinstance(self.points, tuple) or not self.points or len(self.points) > MAX_HISTORY_ROWS:
            raise RedundancyAnalysisError("feature points must be a bounded non-empty immutable tuple")
        if any(not isinstance(point, FeaturePoint) for point in self.points):
            raise RedundancyAnalysisError("feature series rows must be typed FeaturePoint values")
        if any(left.available_at >= right.available_at for left, right in zip(self.points, self.points[1:])):
            raise RedundancyAnalysisError("feature series timestamps must be strictly increasing")


@dataclass(frozen=True, slots=True)
class FilterCorrelation:
    left_feature_id: str
    right_feature_id: str
    observations: int
    correlation: float | None
    redundant_momentum_filter: bool


@dataclass(frozen=True, slots=True)
class StrategyRedundancyReport:
    semantic_trial_sha256: str
    decision_at: datetime
    correlation_threshold: float
    minimum_observations: int
    feature_history_sha256: tuple[tuple[str, str], ...]
    uncovered_feature_ids: tuple[str, ...]
    correlations: tuple[FilterCorrelation, ...]
    declared_idea_count: int
    effective_idea_count: int
    redundant_filter_pairs: tuple[tuple[str, str], ...]
    idea_clusters: tuple[tuple[str, ...], ...]
    report_sha256: str

    @property
    def coverage_complete(self) -> bool:
        return not self.uncovered_feature_ids

    @property
    def has_invalid_redundancy(self) -> bool:
        return bool(self.redundant_filter_pairs)

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.strategy_redundancy_report.v1",
            "semantic_trial_sha256": self.semantic_trial_sha256,
            "decision_at": self.decision_at.isoformat(),
            "correlation_threshold": self.correlation_threshold,
            "minimum_observations": self.minimum_observations,
            "feature_history_sha256": [list(row) for row in self.feature_history_sha256],
            "uncovered_feature_ids": list(self.uncovered_feature_ids),
            "correlations": [
                {
                    "left_feature_id": row.left_feature_id,
                    "right_feature_id": row.right_feature_id,
                    "observations": row.observations,
                    "correlation": row.correlation,
                    "redundant_momentum_filter": row.redundant_momentum_filter,
                }
                for row in self.correlations
            ],
            "declared_idea_count": self.declared_idea_count,
            "effective_idea_count": self.effective_idea_count,
            "redundant_filter_pairs": [list(row) for row in self.redundant_filter_pairs],
            "idea_clusters": [list(row) for row in self.idea_clusters],
        }

    def verify_hash(self) -> bool:
        digest = hashlib.sha256(json.dumps(self.body(), sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()
        return digest == self.report_sha256


def _correlation(left: tuple[float, ...], right: tuple[float, ...]) -> float | None:
    if len(left) != len(right) or len(left) < 2:
        return None
    mean_left = math.fsum(left) / len(left)
    mean_right = math.fsum(right) / len(right)
    centered_left = tuple(value - mean_left for value in left)
    centered_right = tuple(value - mean_right for value in right)
    left_ss = math.fsum(value * value for value in centered_left)
    right_ss = math.fsum(value * value for value in centered_right)
    denominator = math.sqrt(left_ss * right_ss)
    if denominator == 0:
        return None
    return max(-1.0, min(1.0, math.fsum(x * y for x, y in zip(
        centered_left, centered_right, strict=True,
    )) / denominator))


def analyze_strategy_redundancy(
    grammar: StrategyGrammar,
    histories: tuple[FeatureSeries, ...],
    *,
    decision_at: datetime,
    correlation_threshold: float,
    minimum_observations: int,
) -> StrategyRedundancyReport:
    """Report same-source momentum redundancy and correlation-adjusted hypothesis count.

    Correlation evidence is exact-clock aligned and cutoff-safe. Missing feature histories
    remain uncovered and do not reduce the conservative effective-idea count.
    """
    if not isinstance(grammar, StrategyGrammar):
        raise RedundancyAnalysisError("redundancy analysis requires a typed strategy grammar")
    if (not isinstance(decision_at, datetime) or decision_at.tzinfo is None
            or decision_at.utcoffset() is None):
        raise RedundancyAnalysisError("decision_at must be timezone-aware")
    if (isinstance(correlation_threshold, bool) or not isinstance(correlation_threshold, (int, float))
            or not math.isfinite(correlation_threshold) or not 0 < correlation_threshold <= 1):
        raise RedundancyAnalysisError("correlation threshold must be finite and in (0, 1]")
    if type(minimum_observations) is not int or minimum_observations < 3:
        raise RedundancyAnalysisError("minimum correlation observations must be an integer of at least three")
    if len(grammar.feature_transforms) > MAX_TRANSFORMS or len(histories) > MAX_TRANSFORMS:
        raise RedundancyAnalysisError("redundancy feature count exceeds bounded work")
    if len(grammar.feature_transforms) * max(0, len(grammar.feature_transforms) - 1) // 2 > MAX_PAIRWISE_WORK:
        raise RedundancyAnalysisError("redundancy pairwise work exceeds bound")
    by_id = {row.feature_id: row for row in histories}
    if len(by_id) != len(histories):
        raise RedundancyAnalysisError("feature history IDs must be unique")
    transform_by_id = {row.output_id: row for row in grammar.feature_transforms}
    if len(transform_by_id) != len(grammar.feature_transforms):
        raise RedundancyAnalysisError("strategy transform IDs must be unique")
    if set(by_id) - set(transform_by_id):
        raise RedundancyAnalysisError("feature evidence contains IDs outside the candidate graph")
    for series in histories:
        if any(point.available_at > decision_at for point in series.points):
            raise RedundancyAnalysisError("future-available redundancy data is prohibited")
    uncovered = tuple(sorted(
        feature_id for feature_id in transform_by_id
        if feature_id not in by_id or len(by_id[feature_id].points) < minimum_observations
    ))
    shared: dict[tuple[str, str], float | None] = {}
    correlations: list[FilterCorrelation] = []
    redundant_pairs: list[tuple[str, str]] = []
    transform_rows = sorted(grammar.feature_transforms, key=lambda row: row.output_id)
    for index, left_transform in enumerate(transform_rows):
        for right_transform in transform_rows[index + 1:]:
            left_series, right_series = by_id.get(left_transform.output_id), by_id.get(right_transform.output_id)
            value: float | None = None
            count = 0
            if left_series is not None and right_series is not None:
                right_by_time = {point.available_at: point.value for point in right_series.points}
                common = tuple(
                    (point.value, right_by_time[point.available_at]) for point in left_series.points
                    if point.available_at in right_by_time and point.available_at <= decision_at
                )
                count = len(common)
                if count >= minimum_observations:
                    value = _correlation(tuple(row[0] for row in common), tuple(row[1] for row in common))
            key = (left_transform.output_id, right_transform.output_id)
            shared[key] = value
            is_redundant = (
                value is not None and value >= correlation_threshold
                and left_transform.source_feature == right_transform.source_feature
                and left_transform.kind in MOMENTUM_FILTER_KINDS
                and right_transform.kind in MOMENTUM_FILTER_KINDS
            )
            if is_redundant:
                redundant_pairs.append(key)
            correlations.append(FilterCorrelation(*key, count, value, is_redundant))
    uncovered_set = set(uncovered)
    for row in correlations:
        if row.correlation is None:
            uncovered_set.update((row.left_feature_id, row.right_feature_id))
    uncovered = tuple(sorted(uncovered_set))

    idea_ids = tuple(sorted(row.hypothesis_id for row in grammar.economic_hypotheses))
    hypothesis_transforms = {
        hypothesis_id: tuple(row.output_id for row in grammar.feature_transforms if row.hypothesis_id == hypothesis_id)
        for hypothesis_id in idea_ids
    }

    def idea_correlation(left_id: str, right_id: str) -> float | None:
        left_features, right_features = hypothesis_transforms[left_id], hypothesis_transforms[right_id]
        if not left_features or not right_features:
            return None
        values: list[float] = []
        for left_id_feature in left_features:
            for right_id_feature in right_features:
                key = (min(left_id_feature, right_id_feature), max(left_id_feature, right_id_feature))
                value = shared.get(key)
                if value is None:
                    return None
                values.append(value)
        return min(values) if len(values) == len(left_features) * len(right_features) else None

    clusters: list[set[str]] = [{idea_id} for idea_id in idea_ids]
    while True:
        eligible: list[tuple[float, tuple[str, ...], tuple[str, ...]]] = []
        for left_index, left_cluster in enumerate(clusters):
            for right_cluster in clusters[left_index + 1:]:
                cross = [idea_correlation(left, right) for left in left_cluster for right in right_cluster]
                if cross and all(value is not None and value >= correlation_threshold for value in cross):
                    eligible.append((min(value for value in cross if value is not None),
                                     tuple(sorted(left_cluster)), tuple(sorted(right_cluster))))
        if not eligible:
            break
        _, left, right = max(eligible, key=lambda row: (row[0], row[1], row[2]))
        merged = set(left) | set(right)
        clusters = [row for row in clusters if row != set(left) and row != set(right)]
        clusters.append(merged)
        clusters.sort(key=lambda row: tuple(sorted(row)))
    cluster_rows = tuple(sorted((tuple(sorted(row)) for row in clusters)))
    draft = StrategyRedundancyReport(
        semantic_strategy_sha256(grammar), decision_at, float(correlation_threshold), minimum_observations,
        tuple(sorted((row.feature_id, row.source_sha256) for row in histories)), uncovered,
        tuple(correlations), len(idea_ids), len(cluster_rows), tuple(redundant_pairs), cluster_rows, "",
    )
    digest = hashlib.sha256(json.dumps(draft.body(), sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()
    return StrategyRedundancyReport(
        draft.semantic_trial_sha256, draft.decision_at, draft.correlation_threshold,
        draft.minimum_observations, draft.feature_history_sha256, draft.uncovered_feature_ids,
        draft.correlations, draft.declared_idea_count, draft.effective_idea_count,
        draft.redundant_filter_pairs, draft.idea_clusters, digest,
    )


__all__ = [
    "FeatureSeries", "FilterCorrelation", "RedundancyAnalysisError", "StrategyRedundancyReport",
    "analyze_strategy_redundancy",
]
