"""Held-out audit of whether a frozen reward ranks actual economic outcomes."""
from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import dataclass
from typing import Sequence


class RewardMisspecificationError(ValueError):
    """Held-out reward-ranking evidence is invalid or insufficient."""


@dataclass(frozen=True, slots=True)
class RewardRankingObservation:
    candidate_id: str
    holdout_group_id: str
    reward_score: float
    economic_objective: float
    reward_model_sha256: str
    objective_evidence_sha256: str
    partition: str = "HOLDOUT"

    def __post_init__(self) -> None:
        for value, field in ((self.candidate_id, "candidate ID"),
                             (self.holdout_group_id, "holdout group ID")):
            if not isinstance(value, str) or not value.strip():
                raise RewardMisspecificationError(f"{field} is required")
        if self.partition != "HOLDOUT":
            raise RewardMisspecificationError("reward misspecification audit accepts HOLDOUT rows only")
        if not math.isfinite(self.reward_score) or not math.isfinite(self.economic_objective):
            raise RewardMisspecificationError("reward and economic objective must be finite")
        _sha(self.reward_model_sha256, "reward model hash")
        _sha(self.objective_evidence_sha256, "objective evidence hash")


@dataclass(frozen=True, slots=True)
class RewardMisspecificationReport:
    objective_name: str
    observation_count: int
    holdout_group_count: int
    spearman_rank_correlation: float
    pairwise_concordance: float
    spearman_lower_confidence_bound: float | None
    promotion_eligible: bool
    reason: str
    report_sha256: str


def audit_reward_ranking(
    observations: Sequence[RewardRankingObservation], *, objective_name: str,
    minimum_observations: int = 30, minimum_holdout_groups: int = 5,
    bootstrap_samples: int = 1000, confidence: float = 0.95, seed: int = 0,
    minimum_spearman_lower_bound: float = 0.0,
    minimum_pairwise_concordance: float = 0.55,
) -> RewardMisspecificationReport:
    """Compare frozen reward ranks with a predeclared higher-is-better holdout target.

    Bootstrap resampling is clustered by holdout group so observations from one market
    cohort are sampled together. The report is a diagnostic gate, not proof of causal
    profitability or permission to train/promote a policy.
    """
    if not isinstance(objective_name, str) or not objective_name.strip():
        raise RewardMisspecificationError("a predeclared economic objective name is required")
    if (type(minimum_observations) is not int or minimum_observations < 3
            or type(minimum_holdout_groups) is not int or minimum_holdout_groups < 2):
        raise RewardMisspecificationError("minimum sample and group counts are invalid")
    if type(bootstrap_samples) is not int or bootstrap_samples < 200 or type(seed) is not int or seed < 0:
        raise RewardMisspecificationError("at least 200 bootstrap samples and a non-negative seed are required")
    if not math.isfinite(confidence) or not 0.5 < confidence < 1:
        raise RewardMisspecificationError("confidence must be between 0.5 and 1")
    if (not math.isfinite(minimum_spearman_lower_bound)
            or not -1 <= minimum_spearman_lower_bound <= 1
            or not math.isfinite(minimum_pairwise_concordance)
            or not 0.5 <= minimum_pairwise_concordance <= 1):
        raise RewardMisspecificationError("ranking promotion thresholds are invalid")
    rows = tuple(observations)
    if any(not isinstance(row, RewardRankingObservation) for row in rows):
        raise RewardMisspecificationError("typed holdout ranking observations are required")
    if len({row.candidate_id for row in rows}) != len(rows):
        raise RewardMisspecificationError("candidate IDs must be unique within the holdout comparison")
    if len({row.reward_model_sha256 for row in rows}) > 1:
        raise RewardMisspecificationError("one frozen reward model is required per ranking audit")
    if len(rows) < minimum_observations:
        return _report(objective_name, rows, 0.0, 0.0, None, False, "INSUFFICIENT_OBSERVATIONS")
    groups: dict[str, list[RewardRankingObservation]] = {}
    for row in rows:
        groups.setdefault(row.holdout_group_id, []).append(row)
    if len(groups) < minimum_holdout_groups:
        return _report(objective_name, rows, 0.0, 0.0, None, False, "INSUFFICIENT_HOLDOUT_GROUPS")

    rho = _spearman([row.reward_score for row in rows], [row.economic_objective for row in rows])
    concordance = _concordance(rows)
    rng = random.Random(seed)
    keys = sorted(groups)
    bootstrap_values: list[float] = []
    for _ in range(bootstrap_samples):
        sample = [row for group in (keys[rng.randrange(len(keys))] for _ in keys) for row in groups[group]]
        value = _spearman([row.reward_score for row in sample],
                          [row.economic_objective for row in sample])
        if math.isfinite(value):
            bootstrap_values.append(value)
    if len(bootstrap_values) < int(bootstrap_samples * 0.8):
        return _report(objective_name, rows, rho, concordance, None, False, "DEGENERATE_BOOTSTRAP")
    bootstrap_values.sort()
    alpha = 1.0 - confidence
    lower = bootstrap_values[min(len(bootstrap_values) - 1,
                                 max(0, math.floor(alpha * len(bootstrap_values))))]
    eligible = lower > minimum_spearman_lower_bound and concordance >= minimum_pairwise_concordance
    reason = "PASS" if eligible else "REWARD_RANKING_NOT_SUPPORTED_ON_HOLDOUT"
    return _report(objective_name, rows, rho, concordance, lower, eligible, reason)


def _ranks(values: Sequence[float]) -> list[float]:
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    cursor = 0
    while cursor < len(order):
        end = cursor + 1
        while end < len(order) and values[order[end]] == values[order[cursor]]:
            end += 1
        average = (cursor + 1 + end) / 2.0
        for index in order[cursor:end]:
            ranks[index] = average
        cursor = end
    return ranks


def _spearman(first: Sequence[float], second: Sequence[float]) -> float:
    if len(first) < 2 or len(first) != len(second):
        return 0.0
    x, y = _ranks(first), _ranks(second)
    mean_x, mean_y = sum(x) / len(x), sum(y) / len(y)
    covariance = sum((a - mean_x) * (b - mean_y) for a, b in zip(x, y, strict=True))
    variance_x = sum((a - mean_x) ** 2 for a in x)
    variance_y = sum((b - mean_y) ** 2 for b in y)
    if variance_x == 0 or variance_y == 0:
        return math.nan
    return covariance / math.sqrt(variance_x * variance_y)


def _concordance(rows: Sequence[RewardRankingObservation]) -> float:
    concordant = discordant = 0
    for index, left in enumerate(rows):
        for right in rows[index + 1:]:
            reward_delta = left.reward_score - right.reward_score
            objective_delta = left.economic_objective - right.economic_objective
            if reward_delta == 0 or objective_delta == 0:
                continue
            if reward_delta * objective_delta > 0:
                concordant += 1
            else:
                discordant += 1
    total = concordant + discordant
    return concordant / total if total else 0.5


def _report(objective_name: str, rows: Sequence[RewardRankingObservation], rho: float,
            concordance: float, lower: float | None, eligible: bool,
            reason: str) -> RewardMisspecificationReport:
    groups = sorted({row.holdout_group_id for row in rows})
    body = {
        "schema": "fb.learning.reward_misspecification.v1",
        "objective_name": objective_name,
        "observation_count": len(rows),
        "holdout_groups": groups,
        "spearman_rank_correlation": _finite_or_none(rho),
        "pairwise_concordance": concordance,
        "spearman_lower_confidence_bound": _finite_or_none(lower),
        "promotion_eligible": eligible,
        "reason": reason,
        "observation_hashes": sorted(row.objective_evidence_sha256 for row in rows),
        "reward_model_hashes": sorted({row.reward_model_sha256 for row in rows}),
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode("utf-8")).hexdigest()
    return RewardMisspecificationReport(
        objective_name, len(rows), len(groups), float(_finite_or_none(rho) or 0.0),
        concordance, _finite_or_none(lower), eligible, reason, digest)


def _finite_or_none(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


def _sha(value: str, field: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)):
        raise RewardMisspecificationError(f"{field} must be lowercase SHA-256")


__all__ = ["RewardMisspecificationError", "RewardMisspecificationReport",
           "RewardRankingObservation", "audit_reward_ranking"]
