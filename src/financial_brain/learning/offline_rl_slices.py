"""Descriptive learned-policy outcome slices across trading conditions."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass


class OfflineRLSliceError(ValueError):
    """Invalid or incomplete learned-policy slice observations."""


SLICE_DIMENSIONS = ("volatility_regime", "market_direction", "sector", "liquidity", "capital_bucket")


@dataclass(frozen=True, slots=True)
class PolicyOutcomeSlice:
    algorithm: str
    observation_id: str
    net_utility: float | None
    volatility_regime: str
    market_direction: str
    sector: str
    liquidity: str
    capital_bucket: str
    failure_reason: str | None = None


@dataclass(frozen=True, slots=True)
class SliceMetric:
    dimension: str
    category: str
    attempted: int
    completed: int
    failed: int
    mean_net_utility: float | None


@dataclass(frozen=True, slots=True)
class OfflineRLSliceReport:
    algorithm: str
    metrics: tuple[SliceMetric, ...]
    observations_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False


def summarize_policy_outcome_slices(*, algorithm: str,
                                    observations: tuple[PolicyOutcomeSlice, ...]
                                    ) -> OfflineRLSliceReport:
    """Report outcomes by all required context dimensions; no causal claims."""
    if not isinstance(algorithm, str) or not algorithm.strip():
        raise OfflineRLSliceError("algorithm identity is required")
    if not isinstance(observations, tuple) or not observations:
        raise OfflineRLSliceError("nonempty immutable observation tuple is required")
    seen: set[str] = set()
    grouped: dict[tuple[str, str], list[PolicyOutcomeSlice]] = {}
    for row in observations:
        if not isinstance(row, PolicyOutcomeSlice) or row.algorithm != algorithm:
            raise OfflineRLSliceError("typed observations must match the requested algorithm")
        if not isinstance(row.observation_id, str) or not row.observation_id.strip() or row.observation_id in seen:
            raise OfflineRLSliceError("observation identities must be nonempty and unique")
        seen.add(row.observation_id)
        for dimension in SLICE_DIMENSIONS:
            category = getattr(row, dimension)
            if not isinstance(category, str) or not category.strip():
                raise OfflineRLSliceError(f"{dimension} must be classified; use an explicit UNKNOWN category")
            grouped.setdefault((dimension, category), []).append(row)
        if row.net_utility is None:
            if not isinstance(row.failure_reason, str) or not row.failure_reason.strip():
                raise OfflineRLSliceError("failed outcome must preserve its reason")
        elif (isinstance(row.net_utility, bool) or not isinstance(row.net_utility, (int, float))
              or not math.isfinite(row.net_utility) or row.failure_reason is not None):
            raise OfflineRLSliceError("successful net utility must be finite and without failure reason")
    metrics: list[SliceMetric] = []
    for (dimension, category), rows in sorted(grouped.items()):
        values = [float(row.net_utility) for row in rows if row.net_utility is not None]
        metrics.append(SliceMetric(dimension, category, len(rows), len(values),
                                   len(rows) - len(values),
                                   math.fsum(values) / len(values) if values else None))
    serial = [{"algorithm": row.algorithm, "observation_id": row.observation_id,
               "net_utility": row.net_utility, **{name: getattr(row, name) for name in SLICE_DIMENSIONS},
               "failure_reason": row.failure_reason}
              for row in sorted(observations, key=lambda item: item.observation_id)]
    digest = hashlib.sha256(json.dumps(serial, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return OfflineRLSliceReport(algorithm, tuple(metrics), digest)


__all__ = ["OfflineRLSliceError", "OfflineRLSliceReport", "PolicyOutcomeSlice",
           "SLICE_DIMENSIONS", "SliceMetric", "summarize_policy_outcome_slices"]
