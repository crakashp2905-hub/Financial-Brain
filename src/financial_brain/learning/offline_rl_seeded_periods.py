"""Frozen multi-seed, multi-period aggregation for offline-RL experiments."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Mapping


class SeededPeriodError(ValueError):
    """Invalid multi-seed/multi-period protocol or incomplete result matrix."""


@dataclass(frozen=True, slots=True)
class OfflineRLPeriodPlan:
    algorithms: tuple[str, ...]
    seeds: tuple[int, ...]
    periods: tuple[tuple[str, str], ...]
    frozen_at_utc: str
    plan_sha256: str

    @classmethod
    def create(cls, *, algorithms: tuple[str, ...], seeds: tuple[int, ...],
               periods: tuple[tuple[str, str], ...], frozen_at_utc: str) -> "OfflineRLPeriodPlan":
        if (not isinstance(algorithms, tuple) or len(algorithms) < 2
                or any(not isinstance(v, str) or not v.strip() for v in algorithms)
                or len(set(algorithms)) != len(algorithms)):
            raise SeededPeriodError("at least two unique algorithm identities are required")
        if (not isinstance(seeds, tuple) or len(seeds) < 2
                or any(type(v) is not int or v < 0 for v in seeds)
                or len(set(seeds)) != len(seeds)):
            raise SeededPeriodError("at least two unique nonnegative independent seeds are required")
        if (not isinstance(periods, tuple) or len(periods) < 2
                or any(not isinstance(v, tuple) or len(v) != 2
                       or any(not isinstance(part, str) or not part.strip() for part in v)
                       for v in periods)
                or len({p[0] for p in periods}) != len(periods)
                or len({p[1] for p in periods}) != len(periods)):
            raise SeededPeriodError("at least two uniquely identified period/data-hash pairs are required")
        if not isinstance(frozen_at_utc, str) or not frozen_at_utc.endswith("Z"):
            raise SeededPeriodError("freeze timestamp must be explicit UTC ending in Z")
        body = {"schema": "fb.learning.offline_rl_seeded_period_plan.v1",
                "algorithms": algorithms, "seeds": seeds, "periods": periods,
                "frozen_at_utc": frozen_at_utc}
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                           allow_nan=False).encode()).hexdigest()
        return cls(algorithms, seeds, periods, frozen_at_utc, digest)


@dataclass(frozen=True, slots=True)
class PeriodOutcome:
    algorithm: str
    seed: int
    period_id: str
    net_utility: float | None
    failure_reason: str | None = None


@dataclass(frozen=True, slots=True)
class AlgorithmRobustness:
    algorithm: str
    per_period_mean: Mapping[str, float | None]
    worst_period_mean: float | None
    cross_period_range: float | None
    completed_cells: int
    failed_cells: int


@dataclass(frozen=True, slots=True)
class OfflineRLPeriodReport:
    plan_sha256: str
    results: tuple[AlgorithmRobustness, ...]
    outcomes_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False


def summarize_seeded_periods(plan: OfflineRLPeriodPlan,
                             outcomes: tuple[PeriodOutcome, ...]) -> OfflineRLPeriodReport:
    """Aggregate independently seeded results by period and report worst period."""
    if not isinstance(plan, OfflineRLPeriodPlan) or not isinstance(outcomes, tuple):
        raise SeededPeriodError("frozen plan and immutable outcome tuple are required")
    period_ids = tuple(period_id for period_id, _ in plan.periods)
    expected = {(algo, seed, period) for algo in plan.algorithms
                for seed in plan.seeds for period in period_ids}
    seen: set[tuple[str, int, str]] = set()
    values: dict[tuple[str, str], list[float]] = {}
    failed: dict[str, int] = {algo: 0 for algo in plan.algorithms}
    for outcome in outcomes:
        if not isinstance(outcome, PeriodOutcome):
            raise SeededPeriodError("typed outcome record required")
        key = (outcome.algorithm, outcome.seed, outcome.period_id)
        if key not in expected:
            raise SeededPeriodError("outcome is outside frozen algorithm/seed/period plan")
        if key in seen:
            raise SeededPeriodError("duplicate algorithm/seed/period result")
        seen.add(key)
        if outcome.net_utility is None:
            if not isinstance(outcome.failure_reason, str) or not outcome.failure_reason.strip():
                raise SeededPeriodError("failed runs require a failure reason")
            failed[outcome.algorithm] += 1
        else:
            if (isinstance(outcome.net_utility, bool) or not math.isfinite(outcome.net_utility)
                    or outcome.failure_reason is not None):
                raise SeededPeriodError("successful utility must be finite and cannot include failure reason")
            values.setdefault((outcome.algorithm, outcome.period_id), []).append(outcome.net_utility)
    if seen != expected:
        raise SeededPeriodError("every algorithm/seed/period cell must be recorded")

    reports: list[AlgorithmRobustness] = []
    for algorithm in plan.algorithms:
        per_period: dict[str, float | None] = {}
        for period in period_ids:
            samples = values.get((algorithm, period), [])
            # A period is not ranked if even one planned seed failed. This avoids
            # survivorship filtering among stochastic runs.
            per_period[period] = (math.fsum(samples) / len(samples)
                                  if len(samples) == len(plan.seeds) else None)
        valid = [value for value in per_period.values() if value is not None]
        reports.append(AlgorithmRobustness(
            algorithm, per_period, min(valid) if len(valid) == len(period_ids) else None,
            max(valid) - min(valid) if len(valid) == len(period_ids) else None,
            sum(len(values.get((algorithm, period), [])) for period in period_ids),
            failed[algorithm],
        ))
    serial = [{"algorithm": row.algorithm, "seed": row.seed, "period": row.period_id,
               "net_utility": row.net_utility, "failure_reason": row.failure_reason}
              for row in sorted(outcomes, key=lambda item: (item.algorithm, item.seed, item.period_id))]
    digest = hashlib.sha256(json.dumps(serial, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return OfflineRLPeriodReport(plan.plan_sha256, tuple(reports), digest)


__all__ = ["AlgorithmRobustness", "OfflineRLPeriodPlan", "OfflineRLPeriodReport",
           "PeriodOutcome", "SeededPeriodError", "summarize_seeded_periods"]
