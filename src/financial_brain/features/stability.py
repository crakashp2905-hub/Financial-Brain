"""Point-in-time feature stability and drift monitoring by instrument/regime/provider."""
from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timezone
from statistics import fmean, pstdev
from typing import Any


class FeatureStabilityError(ValueError):
    """Feature monitoring input or policy violates its contract."""


def _aware(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise FeatureStabilityError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class FeatureObservation:
    feature_id: str
    instrument_id: str
    regime: str
    provider: str
    session_date: date
    available_at: datetime
    value: float | None

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip() for value in (
                self.feature_id, self.instrument_id, self.regime, self.provider)):
            raise FeatureStabilityError("feature, instrument, regime and provider IDs are required")
        if not isinstance(self.session_date, date):
            raise FeatureStabilityError("session_date is required")
        _aware(self.available_at, "available_at")
        if self.value is not None and (
                isinstance(self.value, bool) or not isinstance(self.value, (float, int))
                or not math.isfinite(self.value)):
            raise FeatureStabilityError("feature value must be finite numeric or missing")


@dataclass(frozen=True, slots=True)
class FeatureStabilityPolicy:
    reference_start: date
    reference_end: date
    current_start: date
    current_end: date
    as_of: datetime
    min_observations: int = 20
    psi_threshold: float = 0.20
    mean_shift_threshold: float = 1.0
    missingness_delta_threshold: float = 0.10
    quantile_bins: int = 10

    def __post_init__(self) -> None:
        if (self.reference_start > self.reference_end or self.current_start > self.current_end
                or self.reference_end >= self.current_start):
            raise FeatureStabilityError("reference and current windows must be ordered and non-overlapping")
        _aware(self.as_of, "as_of")
        if type(self.min_observations) is not int or self.min_observations < 2:
            raise FeatureStabilityError("min_observations must be an integer of at least two")
        if type(self.quantile_bins) is not int or not 2 <= self.quantile_bins <= 100:
            raise FeatureStabilityError("quantile_bins must be between 2 and 100")
        thresholds = (self.psi_threshold, self.mean_shift_threshold,
                      self.missingness_delta_threshold)
        if any(isinstance(value, bool) or not isinstance(value, (float, int))
               or not math.isfinite(value) or value < 0 for value in thresholds):
            raise FeatureStabilityError("drift thresholds must be finite and non-negative")


def _psi(reference: list[float], current: list[float], bins: int) -> float:
    ordered = sorted(reference)
    internal = sorted({ordered[min(len(ordered) - 1, int(index * len(ordered) / bins))]
                       for index in range(1, bins)})
    edges = [-math.inf, *internal, math.inf]
    ref_counts = [0] * (len(edges) - 1)
    cur_counts = [0] * (len(edges) - 1)
    for value in reference:
        ref_counts[bisect_right(edges, value) - 1] += 1
    for value in current:
        cur_counts[bisect_right(edges, value) - 1] += 1
    smooth = 0.5
    ref_total, cur_total = len(reference) + smooth * len(ref_counts), len(current) + smooth * len(cur_counts)
    score = 0.0
    for ref_count, cur_count in zip(ref_counts, cur_counts, strict=True):
        ref_share = (ref_count + smooth) / ref_total
        cur_share = (cur_count + smooth) / cur_total
        score += (cur_share - ref_share) * math.log(cur_share / ref_share)
    return score


def evaluate_feature_stability(
    observations: tuple[FeatureObservation, ...] | list[FeatureObservation],
    policy: FeatureStabilityPolicy,
) -> dict[str, Any]:
    """Compare feature distributions without using observations unavailable by ``as_of``.

    The report is a monitoring diagnostic. ALERT never triggers model retraining or a
    trading action; consumers must use a separate approval and validation process.
    """
    if not isinstance(policy, FeatureStabilityPolicy):
        raise FeatureStabilityError("a typed FeatureStabilityPolicy is required")
    if any(not isinstance(row, FeatureObservation) for row in observations):
        raise FeatureStabilityError("all inputs must be FeatureObservation records")
    as_of = _aware(policy.as_of, "as_of")
    grouped: dict[tuple[str, str, str, str], tuple[list[FeatureObservation], list[FeatureObservation]]] = {}
    for row in observations:
        if row.available_at > as_of:
            continue
        key = (row.feature_id, row.instrument_id, row.regime, row.provider)
        if key not in grouped:
            grouped[key] = ([], [])
        if policy.reference_start <= row.session_date <= policy.reference_end:
            grouped[key][0].append(row)
        elif policy.current_start <= row.session_date <= policy.current_end:
            grouped[key][1].append(row)

    reports = []
    for key in sorted(grouped):
        reference_rows, current_rows = grouped[key]
        reference = [float(row.value) for row in reference_rows if row.value is not None]
        current = [float(row.value) for row in current_rows if row.value is not None]
        missing_reference = sum(row.value is None for row in reference_rows)
        missing_current = sum(row.value is None for row in current_rows)
        reasons: list[str] = []
        if min(len(reference_rows), len(current_rows)) < policy.min_observations:
            status = "INSUFFICIENT_DATA"
            psi = mean_shift = missingness_delta = None
        elif not reference or not current:
            status = "ALERT"
            psi = mean_shift = None
            missingness_delta = abs(
                missing_current / len(current_rows) - missing_reference / len(reference_rows))
            reasons.append("NO_NUMERIC_VALUES_IN_ONE_WINDOW")
            if missingness_delta >= policy.missingness_delta_threshold:
                reasons.append("MISSINGNESS_DELTA_THRESHOLD_EXCEEDED")
        else:
            psi = _psi(reference, current, policy.quantile_bins)
            scale = max(pstdev(reference), 1e-12)
            mean_shift = abs(fmean(current) - fmean(reference)) / scale
            missingness_delta = abs(
                missing_current / len(current_rows) - missing_reference / len(reference_rows))
            if psi >= policy.psi_threshold:
                reasons.append("PSI_THRESHOLD_EXCEEDED")
            if mean_shift >= policy.mean_shift_threshold:
                reasons.append("STANDARDIZED_MEAN_SHIFT_THRESHOLD_EXCEEDED")
            if missingness_delta >= policy.missingness_delta_threshold:
                reasons.append("MISSINGNESS_DELTA_THRESHOLD_EXCEEDED")
            status = "ALERT" if reasons else "STABLE"
        reports.append({
            "feature_id": key[0], "instrument_id": key[1], "regime": key[2], "provider": key[3],
            "status": status, "reference_count": len(reference_rows),
            "current_count": len(current_rows), "reference_missing_count": missing_reference,
            "current_missing_count": missing_current, "psi": psi,
            "standardized_mean_shift": mean_shift, "missingness_delta": missingness_delta,
            "alert_reasons": reasons,
        })
    return {
        "schema": "fb.feature-stability-report.v1", "as_of": as_of.isoformat(),
        "reference_window": [policy.reference_start.isoformat(), policy.reference_end.isoformat()],
        "current_window": [policy.current_start.isoformat(), policy.current_end.isoformat()],
        "policy": {"min_observations": policy.min_observations,
                   "psi_threshold": policy.psi_threshold,
                   "mean_shift_threshold": policy.mean_shift_threshold,
                   "missingness_delta_threshold": policy.missingness_delta_threshold,
                   "quantile_bins": policy.quantile_bins},
        "groups": reports,
        "summary": {"group_count": len(reports),
                    "alert_count": sum(row["status"] == "ALERT" for row in reports),
                    "insufficient_count": sum(row["status"] == "INSUFFICIENT_DATA" for row in reports),
                    "stable_count": sum(row["status"] == "STABLE" for row in reports)},
        "automatic_retraining": False,
    }


__all__ = ["FeatureObservation", "FeatureStabilityError", "FeatureStabilityPolicy",
           "evaluate_feature_stability"]
