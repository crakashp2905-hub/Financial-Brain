"""Conditional permutation and targeted feature-source ablation diagnostics."""
from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum

from financial_brain.research.strategy_source_families import StrategySourceFamily


class SourceAblationError(ValueError):
    """Source-attribution evidence is malformed, leaked, or not conditionally permuted."""


class SourceAttributionStatus(StrEnum):
    SOURCE_DRIVES_GAIN = "SOURCE_DRIVES_GAIN"
    NO_MATERIAL_GAIN = "NO_MATERIAL_GAIN"
    INCONCLUSIVE = "INCONCLUSIVE"


def _sha(value: str, name: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise SourceAblationError(f"{name} must be lowercase SHA-256")


def _time(value: datetime, name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise SourceAblationError(f"{name} must be timezone-aware")


def _finite(value: float, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise SourceAblationError(f"{name} must be finite")


@dataclass(frozen=True, slots=True)
class ConditionalPermutationRow:
    fold_id: str
    observation_id: str
    stratum_id: str
    source_observation_id: str
    permuted_from_observation_id: str
    model_trained_through: datetime
    source_value: float
    permuted_source_value: float
    decision_at: datetime
    source_available_at: datetime
    stratum_available_at: datetime
    outcome_at: datetime
    actual: float
    full_prediction: float
    ablated_prediction: float
    permuted_prediction: float

    def __post_init__(self) -> None:
        for value, name in ((self.fold_id, "fold ID"), (self.observation_id, "observation ID"),
                            (self.stratum_id, "conditional stratum ID"),
                            (self.source_observation_id, "source observation ID"),
                            (self.permuted_from_observation_id, "permutation source ID")):
            if not isinstance(value, str) or not value.strip():
                raise SourceAblationError(f"{name} is required")
        for timestamp, name in ((self.model_trained_through, "model training cutoff"),
                                (self.decision_at, "decision time"),
                                (self.source_available_at, "source availability time"),
                                (self.stratum_available_at, "stratum availability time"),
                                (self.outcome_at, "outcome time")):
            _time(timestamp, name)
        if not self.model_trained_through < self.decision_at < self.outcome_at:
            raise SourceAblationError("model training, decision, and outcome clocks must be ordered")
        if self.source_available_at > self.decision_at or self.stratum_available_at > self.decision_at:
            raise SourceAblationError("source and conditioning stratum must be available at decision time")
        for number, name in ((self.source_value, "source value"),
                             (self.permuted_source_value, "permuted source value"), (self.actual, "actual"),
                             (self.full_prediction, "full prediction"),
                             (self.ablated_prediction, "ablated prediction"),
                             (self.permuted_prediction, "permuted prediction")):
            _finite(number, name)


@dataclass(frozen=True, slots=True)
class SourceAttributionReport:
    source_family: StrategySourceFamily
    status: SourceAttributionStatus
    observations: int
    folds: int
    full_mean_squared_error: float
    ablated_mean_squared_error: float
    permuted_mean_squared_error: float
    ablation_gain: float
    ablation_gain_ci95: tuple[float, float]
    conditional_permutation_gain: float
    conditional_permutation_gain_ci95: tuple[float, float]
    material_gain_threshold: float
    evidence_sha256: str
    report_sha256: str

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.strategy_source_attribution.v1",
            "source_family": self.source_family.value,
            "status": self.status.value,
            "observations": self.observations,
            "folds": self.folds,
            "full_mean_squared_error": self.full_mean_squared_error,
            "ablated_mean_squared_error": self.ablated_mean_squared_error,
            "permuted_mean_squared_error": self.permuted_mean_squared_error,
            "ablation_gain": self.ablation_gain,
            "ablation_gain_ci95": list(self.ablation_gain_ci95),
            "conditional_permutation_gain": self.conditional_permutation_gain,
            "conditional_permutation_gain_ci95": list(self.conditional_permutation_gain_ci95),
            "material_gain_threshold": self.material_gain_threshold,
            "evidence_sha256": self.evidence_sha256,
        }

    def verify_hash(self) -> bool:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest() == self.report_sha256


def _nw_interval(values: tuple[float, ...]) -> tuple[float, float]:
    count = len(values)
    mean = math.fsum(values) / count
    centered = tuple(value - mean for value in values)
    lags = min(5, count // 4)
    variance = math.fsum(value * value for value in centered) / count
    for lag in range(1, lags + 1):
        covariance = math.fsum(centered[i] * centered[i - lag]
                               for i in range(lag, count)) / count
        variance += 2 * (1 - lag / (lags + 1)) * covariance
    se = math.sqrt(max(0.0, variance) / count)
    return mean - 1.96 * se, mean + 1.96 * se


def evaluate_source_attribution(
    *,
    source_family: StrategySourceFamily,
    rows: tuple[ConditionalPermutationRow, ...],
    permutation_seed: int,
    source_manifest_sha256: str,
    model_sha256: str,
    outcome_manifest_sha256: str,
    evaluation_protocol_sha256: str,
    minimum_observations: int = 30,
    minimum_material_gain: float = 0.0,
) -> SourceAttributionReport:
    """Verify within-stratum feature permutation and measure full-vs-ablated OOS loss."""
    if not isinstance(source_family, StrategySourceFamily):
        raise SourceAblationError("source family must use the canonical typed registry")
    for value, name in ((source_manifest_sha256, "source manifest hash"),
                        (model_sha256, "model hash"),
                        (outcome_manifest_sha256, "outcome manifest hash"),
                        (evaluation_protocol_sha256, "evaluation protocol hash")):
        _sha(value, name)
    if type(permutation_seed) is not int or permutation_seed < 0:
        raise SourceAblationError("conditional permutation seed must be a non-negative integer")
    if type(minimum_observations) is not int or minimum_observations < 3:
        raise SourceAblationError("minimum observations must be an integer of at least three")
    _finite(minimum_material_gain, "minimum material gain")
    if minimum_material_gain < 0:
        raise SourceAblationError("minimum material gain cannot be negative")
    if not isinstance(rows, tuple) or len(rows) < 2 or any(not isinstance(row, ConditionalPermutationRow) for row in rows):
        raise SourceAblationError("source attribution requires an immutable tuple of typed rows")
    if any(left.decision_at >= right.decision_at for left, right in zip(rows, rows[1:])):
        raise SourceAblationError("source attribution rows must be chronological")
    if len({row.observation_id for row in rows}) != len(rows):
        raise SourceAblationError("observation IDs must be unique")

    grouped: dict[tuple[str, str], list[ConditionalPermutationRow]] = {}
    fold_order: list[str] = []
    for row in rows:
        if not fold_order or row.fold_id != fold_order[-1]:
            if row.fold_id in fold_order:
                raise SourceAblationError("held-out folds must be chronological and contiguous")
            fold_order.append(row.fold_id)
        grouped.setdefault((row.fold_id, row.stratum_id), []).append(row)
    if len(fold_order) < 2:
        raise SourceAblationError("source attribution requires at least two held-out folds")
    by_id = {row.observation_id: row for row in rows}
    rng = random.Random(permutation_seed)
    for key in sorted(grouped):
        group = grouped[key]
        if len(group) < 2:
            raise SourceAblationError("each conditional stratum needs at least two observations")
        shuffled = [row.observation_id for row in group]
        for _ in range(100):
            rng.shuffle(shuffled)
            if all(source_id != row.observation_id for row, source_id in zip(group, shuffled, strict=True)):
                break
        else:
            raise SourceAblationError("could not generate a non-identity within-stratum permutation")
        expected = dict(zip((row.observation_id for row in group), shuffled, strict=True))
        for row in group:
            assigned = expected[row.observation_id]
            if row.permuted_from_observation_id != assigned:
                raise SourceAblationError("conditional permutation does not match the frozen seed and stratum")
            if by_id[assigned].fold_id != row.fold_id or by_id[assigned].stratum_id != row.stratum_id:
                raise SourceAblationError("conditional permutation crossed fold or stratum boundaries")
            if row.permuted_source_value != by_id[assigned].source_value:
                raise SourceAblationError("permuted source value does not match its within-stratum donor")

    full_losses = tuple((row.actual - row.full_prediction) ** 2 for row in rows)
    ablated_losses = tuple((row.actual - row.ablated_prediction) ** 2 for row in rows)
    permuted_losses = tuple((row.actual - row.permuted_prediction) ** 2 for row in rows)
    ablation_gains = tuple(ablated - full for ablated, full in zip(ablated_losses, full_losses, strict=True))
    permutation_gains = tuple(permuted - full for permuted, full in zip(permuted_losses, full_losses, strict=True))
    ablation_gain = math.fsum(ablation_gains) / len(rows)
    permutation_gain = math.fsum(permutation_gains) / len(rows)
    ablation_ci = _nw_interval(ablation_gains)
    permutation_ci = _nw_interval(permutation_gains)
    if len(rows) < minimum_observations:
        status = SourceAttributionStatus.INCONCLUSIVE
    elif ablation_ci[0] > minimum_material_gain and permutation_ci[0] > minimum_material_gain:
        status = SourceAttributionStatus.SOURCE_DRIVES_GAIN
    elif ablation_ci[1] <= minimum_material_gain and permutation_ci[1] <= minimum_material_gain:
        status = SourceAttributionStatus.NO_MATERIAL_GAIN
    else:
        status = SourceAttributionStatus.INCONCLUSIVE
    evidence_body = {
        "source_family": source_family.value, "permutation_seed": permutation_seed,
        "source_manifest_sha256": source_manifest_sha256, "model_sha256": model_sha256,
        "outcome_manifest_sha256": outcome_manifest_sha256,
        "evaluation_protocol_sha256": evaluation_protocol_sha256,
        "rows": [{name: (value.isoformat() if isinstance(value, datetime) else value)
                  for name, value in asdict(row).items()} for row in rows],
    }
    evidence_hash = hashlib.sha256(json.dumps(evidence_body, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    report = SourceAttributionReport(source_family, status, len(rows), len(fold_order),
        math.fsum(full_losses) / len(rows), math.fsum(ablated_losses) / len(rows),
        math.fsum(permuted_losses) / len(rows), ablation_gain, ablation_ci,
        permutation_gain, permutation_ci, minimum_material_gain, evidence_hash, "")
    report_hash = hashlib.sha256(json.dumps(report.body(), sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return SourceAttributionReport(source_family, status, len(rows), len(fold_order),
        report.full_mean_squared_error, report.ablated_mean_squared_error,
        report.permuted_mean_squared_error, ablation_gain, ablation_ci,
        permutation_gain, permutation_ci, minimum_material_gain, evidence_hash, report_hash)


def conditional_permutation_sources(
    groups: tuple[tuple[str, str, str], ...], *, seed: int,
) -> dict[str, str]:
    """Return deterministic observation -> source-observation assignment within fold/stratum.

    Input rows are ``(fold_id, stratum_id, observation_id)`` in chronological order.
    This helper generates a non-identity derangement where every stratum has at least 2 rows.
    """
    if type(seed) is not int or seed < 0:
        raise SourceAblationError("conditional permutation seed must be a non-negative integer")
    grouped: dict[tuple[str, str], list[str]] = {}
    for fold_id, stratum_id, observation_id in groups:
        grouped.setdefault((fold_id, stratum_id), []).append(observation_id)
    rng = random.Random(seed)
    result: dict[str, str] = {}
    for key in sorted(grouped):
        observations = grouped[key]
        if len(observations) < 2 or len(set(observations)) != len(observations):
            raise SourceAblationError("conditional permutation strata need at least two unique observations")
        shuffled = observations.copy()
        for _ in range(100):
            rng.shuffle(shuffled)
            if all(left != right for left, right in zip(observations, shuffled, strict=True)):
                break
        else:
            raise SourceAblationError("could not generate a non-identity conditional permutation")
        result.update(zip(observations, shuffled, strict=True))
    return result


__all__ = ["ConditionalPermutationRow", "SourceAttributionReport", "SourceAttributionStatus",
           "SourceAblationError", "conditional_permutation_sources", "evaluate_source_attribution"]
