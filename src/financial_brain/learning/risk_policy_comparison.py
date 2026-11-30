"""Matched-sample and matched-cost comparison of risk-sensitive policy objectives."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping


class RiskPolicyComparisonError(ValueError):
    """Invalid matched risk-policy cohort or cost assumptions."""


REQUIRED_RISK_POLICIES = ("MEAN_RETURN", "MEAN_VARIANCE", "CVAR", "DOWNSIDE_UTILITY")


@dataclass(frozen=True, slots=True)
class MatchedRiskEpisode:
    episode_id: str
    data_sha256: str
    cost_model_sha256: str
    gross_returns: Mapping[str, float]
    cost_fractions: Mapping[str, float]

    def __post_init__(self) -> None:
        for name in ("gross_returns", "cost_fractions"):
            values = getattr(self, name)
            if not isinstance(values, Mapping):
                raise RiskPolicyComparisonError(f"{name} must be a policy mapping")
            object.__setattr__(self, name, MappingProxyType(dict(values)))


@dataclass(frozen=True, slots=True)
class RiskPolicyMetric:
    policy: str
    mean_net_return: float
    variance_net_return: float
    cvar_lower_tail_return: float
    downside_semivariance: float
    objective_score: float


@dataclass(frozen=True, slots=True)
class MatchedRiskPolicyReport:
    dataset_sha256: str
    cost_model_sha256: str
    episode_count: int
    episode_ids_sha256: str
    scored_returns_sha256: str
    scored_costs_sha256: str
    tail_probability: float
    mean_variance_penalty: float
    downside_penalty: float
    metrics: tuple[RiskPolicyMetric, ...]
    report_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False


def compare_matched_risk_policies(*, episodes: tuple[MatchedRiskEpisode, ...],
                                  dataset_sha256: str, cost_model_sha256: str,
                                  tail_probability: float = 0.05,
                                  mean_variance_penalty: float = 1.0,
                                  downside_penalty: float = 1.0) -> MatchedRiskPolicyReport:
    """Compute four net-return objectives over the exact same episode/cost cohort."""
    for name, digest in (("dataset_sha256", dataset_sha256), ("cost_model_sha256", cost_model_sha256)):
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise RiskPolicyComparisonError(f"{name} must be lowercase SHA-256")
    if not isinstance(episodes, tuple) or len(episodes) < 20:
        raise RiskPolicyComparisonError("at least 20 immutable matched episodes are required")
    if any(not 0 < x < 0.5 for x in (tail_probability,)):
        raise RiskPolicyComparisonError("tail probability must be in (0, 0.5)")
    penalties = (mean_variance_penalty, downside_penalty)
    if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x < 0 for x in penalties):
        raise RiskPolicyComparisonError("risk-aversion penalties must be finite and nonnegative")
    episode_ids: list[str] = []
    observed_hashes: set[str] = set()
    by_policy: dict[str, list[float]] = {policy: [] for policy in REQUIRED_RISK_POLICIES}
    for row in episodes:
        if not isinstance(row, MatchedRiskEpisode) or not isinstance(row.episode_id, str) or not row.episode_id.strip():
            raise RiskPolicyComparisonError("typed episodes with nonempty identities are required")
        if row.episode_id in episode_ids:
            raise RiskPolicyComparisonError("episode IDs must be unique")
        episode_ids.append(row.episode_id)
        if row.data_sha256 != dataset_sha256:
            raise RiskPolicyComparisonError("episode data identity does not match frozen dataset")
        if row.cost_model_sha256 != cost_model_sha256:
            raise RiskPolicyComparisonError("episode cost-model identity does not match frozen cost model")
        observed_hashes.add(row.data_sha256)
        if set(row.gross_returns) != set(REQUIRED_RISK_POLICIES) or set(row.cost_fractions) != set(REQUIRED_RISK_POLICIES):
            raise RiskPolicyComparisonError("every policy needs gross return and cost on every identical episode")
        for policy in REQUIRED_RISK_POLICIES:
            gross, cost = row.gross_returns[policy], row.cost_fractions[policy]
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                   for v in (gross, cost)) or cost < 0:
                raise RiskPolicyComparisonError("gross returns and nonnegative costs must be finite")
            by_policy[policy].append(gross - cost)
    if observed_hashes != {dataset_sha256}:
        raise RiskPolicyComparisonError("cohort contains unmatched dataset identities")

    metrics: list[RiskPolicyMetric] = []
    for policy in REQUIRED_RISK_POLICIES:
        values = by_policy[policy]
        mean = math.fsum(values) / len(values)
        variance = math.fsum((value - mean) ** 2 for value in values) / len(values)
        tail_count = max(1, math.ceil(tail_probability * len(values)))
        lower_tail = math.fsum(sorted(values)[:tail_count]) / tail_count
        downside = math.fsum(min(0.0, value) ** 2 for value in values) / len(values)
        if policy == "MEAN_RETURN":
            score = mean
        elif policy == "MEAN_VARIANCE":
            score = mean - mean_variance_penalty * variance
        elif policy == "CVAR":
            score = lower_tail
        else:
            score = mean - downside_penalty * downside
        metrics.append(RiskPolicyMetric(policy, mean, variance, lower_tail, downside, score))
    ids_hash = hashlib.sha256(json.dumps(episode_ids, separators=(",", ":")).encode()).hexdigest()
    scored_costs_hash = hashlib.sha256(json.dumps(
        [(row.episode_id, {policy: row.cost_fractions[policy] for policy in REQUIRED_RISK_POLICIES})
         for row in episodes], sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    scored_returns_hash = hashlib.sha256(json.dumps(
        [(row.episode_id, {policy: row.gross_returns[policy] for policy in REQUIRED_RISK_POLICIES})
         for row in episodes], sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    body = {"schema": "fb.learning.matched_risk_policy_comparison.v1",
            "dataset_sha256": dataset_sha256, "cost_model_sha256": cost_model_sha256,
            "episode_ids_sha256": ids_hash, "episode_count": len(episodes),
            "scored_returns_sha256": scored_returns_hash,
            "scored_costs_sha256": scored_costs_hash,
            "tail_probability": tail_probability,
            "mean_variance_penalty": mean_variance_penalty, "downside_penalty": downside_penalty,
            "metrics": [{name: getattr(item, name) for name in item.__dataclass_fields__} for item in metrics],
            "research_only": True, "promotion_authorized": False}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return MatchedRiskPolicyReport(dataset_sha256, cost_model_sha256, len(episodes),
                                   ids_hash, scored_returns_hash, scored_costs_hash,
                                   tail_probability, mean_variance_penalty, downside_penalty,
                                   tuple(metrics), digest)


def verify_matched_risk_policy_report(report: MatchedRiskPolicyReport) -> bool:
    """Verify report integrity against its frozen identities, parameters, and metrics."""
    if not isinstance(report, MatchedRiskPolicyReport):
        return False
    if (type(report.episode_count) is not int or report.episode_count < 20
            or report.research_only is not True or report.promotion_authorized is not False
            or not isinstance(report.metrics, tuple)
            or any(not isinstance(row, RiskPolicyMetric) for row in report.metrics)
            or tuple(row.policy for row in report.metrics) != REQUIRED_RISK_POLICIES):
        return False
    body = {
        "schema": "fb.learning.matched_risk_policy_comparison.v1",
        "dataset_sha256": report.dataset_sha256,
        "cost_model_sha256": report.cost_model_sha256,
        "episode_ids_sha256": report.episode_ids_sha256,
        "episode_count": report.episode_count,
        "scored_returns_sha256": report.scored_returns_sha256,
        "scored_costs_sha256": report.scored_costs_sha256,
        "tail_probability": report.tail_probability,
        "mean_variance_penalty": report.mean_variance_penalty,
        "downside_penalty": report.downside_penalty,
        "metrics": [{name: getattr(item, name) for name in item.__dataclass_fields__}
                    for item in report.metrics],
        "research_only": True,
        "promotion_authorized": False,
    }
    try:
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                          allow_nan=False).encode()).hexdigest()
    except (TypeError, ValueError):
        return False
    return digest == report.report_sha256


__all__ = ["MatchedRiskEpisode", "MatchedRiskPolicyReport", "RiskPolicyComparisonError",
           "RiskPolicyMetric", "REQUIRED_RISK_POLICIES", "compare_matched_risk_policies",
           "verify_matched_risk_policy_report"]
