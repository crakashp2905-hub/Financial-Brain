"""Paired optimistic-zero-cost versus settled-base-cost learning diagnostics."""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum


class CostDominanceError(ValueError):
    """Invalid paired cost-dominance evidence or aggregation contract."""


def _sha(value: str, name: str) -> None:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise CostDominanceError(f"{name} must be a lowercase SHA-256 digest")


class CostPatternClass(StrEnum):
    INSUFFICIENT_SAMPLE = "INSUFFICIENT_SAMPLE"
    NO_GROSS_ADVANTAGE = "NO_GROSS_ADVANTAGE"
    COST_DOMINATED = "COST_DOMINATED"
    AFTER_COST_SURVIVES = "AFTER_COST_SURVIVES"


@dataclass(frozen=True, slots=True)
class CostOutcome:
    """Same-candidate episode gross P&L paired with its settled base-cost debit.

    Returns and costs use basis points of the same declared episode notional.
    Evidence hashes bind source records; a production caller must verify those
    source records before constructing this diagnostic input.
    """

    episode_id: str
    pattern_id: str
    gross_return_bps: Decimal
    base_cost_bps: Decimal
    candidate_sha256: str
    cohort_sha256: str
    cost_schedule_sha256: str
    gross_evidence_sha256: str
    settled_cost_evidence_sha256: str

    def __post_init__(self) -> None:
        if not self.episode_id.strip() or not self.pattern_id.strip():
            raise CostDominanceError("episode and pattern identities are required")
        if (not isinstance(self.gross_return_bps, Decimal)
                or not self.gross_return_bps.is_finite()
                or not isinstance(self.base_cost_bps, Decimal)
                or not self.base_cost_bps.is_finite() or self.base_cost_bps < 0):
            raise CostDominanceError("gross return must be finite and cost a nonnegative Decimal")
        for name in ("candidate_sha256", "cohort_sha256", "cost_schedule_sha256",
                     "gross_evidence_sha256", "settled_cost_evidence_sha256"):
            _sha(getattr(self, name), name)


@dataclass(frozen=True, slots=True)
class CostPatternResult:
    pattern_id: str
    episode_count: int
    mean_zero_cost_upper_bound_bps: Decimal
    mean_base_cost_bps: Decimal
    mean_after_cost_return_bps: Decimal
    cost_dominated_fraction: Decimal
    classification: CostPatternClass


@dataclass(frozen=True, slots=True)
class CostDominanceReport:
    candidate_sha256: str
    cohort_sha256: str
    cost_schedule_sha256: str
    minimum_episodes: int
    hurdle_bps: Decimal
    patterns: tuple[CostPatternResult, ...]
    report_sha256: str


def compare_zero_cost_upper_bound(
    outcomes: tuple[CostOutcome, ...], *, minimum_episodes: int = 20,
    hurdle_bps: Decimal = Decimal(0),
) -> CostDominanceReport:
    """Compare a deliberately optimistic zero-cost bound with paired paper costs.

    The zero-cost upper bound preserves each observed gross outcome and removes
    only its cost debit. It is not a claim that costless execution is attainable.
    Pattern labels use descriptive means and the caller's frozen minimum sample;
    this helper does not provide statistical inference or validate source receipts.
    """
    if not outcomes or type(minimum_episodes) is not int or minimum_episodes < 1:
        raise CostDominanceError("outcomes and a positive minimum sample are required")
    if not isinstance(hurdle_bps, Decimal) or not hurdle_bps.is_finite():
        raise CostDominanceError("hurdle_bps must be a finite Decimal")
    identity = {(row.candidate_sha256, row.cohort_sha256, row.cost_schedule_sha256)
                for row in outcomes}
    if len(identity) != 1:
        raise CostDominanceError("paired comparison must share candidate, cohort, and cost schedule")
    episode_ids = [row.episode_id for row in outcomes]
    if len(set(episode_ids)) != len(episode_ids):
        raise CostDominanceError("episode outcomes must be unique")

    groups: dict[str, list[CostOutcome]] = defaultdict(list)
    for row in outcomes:
        groups[row.pattern_id].append(row)
    results = []
    for pattern_id, rows in sorted(groups.items()):
        count = Decimal(len(rows))
        upper = sum((row.gross_return_bps for row in rows), Decimal(0)) / count
        costs = sum((row.base_cost_bps for row in rows), Decimal(0)) / count
        net = upper - costs
        dominated = sum((row.gross_return_bps > hurdle_bps
                         and row.gross_return_bps - row.base_cost_bps <= hurdle_bps
                         for row in rows), 0)
        if len(rows) < minimum_episodes:
            classification = CostPatternClass.INSUFFICIENT_SAMPLE
        elif upper <= hurdle_bps:
            classification = CostPatternClass.NO_GROSS_ADVANTAGE
        elif net <= hurdle_bps:
            classification = CostPatternClass.COST_DOMINATED
        else:
            classification = CostPatternClass.AFTER_COST_SURVIVES
        results.append(CostPatternResult(
            pattern_id, len(rows), upper, costs, net,
            Decimal(dominated) / count, classification,
        ))
    candidate, cohort, schedule = next(iter(identity))
    payload = {
        "candidate": candidate, "cohort": cohort, "cost_schedule": schedule,
        "minimum_episodes": minimum_episodes, "hurdle_bps": str(hurdle_bps),
        "patterns": [{
            "pattern_id": row.pattern_id, "episode_count": row.episode_count,
            "zero_cost_upper_bound_bps": str(row.mean_zero_cost_upper_bound_bps),
            "base_cost_bps": str(row.mean_base_cost_bps),
            "after_cost_bps": str(row.mean_after_cost_return_bps),
            "cost_dominated_fraction": str(row.cost_dominated_fraction),
            "classification": row.classification.value,
        } for row in results],
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"))
                            .encode("utf-8")).hexdigest()
    return CostDominanceReport(candidate, cohort, schedule, minimum_episodes,
                               hurdle_bps, tuple(results), digest)


__all__ = [
    "CostDominanceError", "CostDominanceReport", "CostOutcome", "CostPatternClass",
    "CostPatternResult", "compare_zero_cost_upper_bound",
]
