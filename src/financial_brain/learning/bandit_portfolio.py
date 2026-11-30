"""Portfolio-level concentration and correlation projection for bandit arms."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Mapping

from financial_brain.forward_edge.risk_allocator import (
    CandidateRisk,
    RiskAllocationPolicy,
    RiskAllocatorError,
    allocate_with_risk_controls,
)

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class BanditPortfolioError(ValueError):
    """Invalid arm exposure or correlated portfolio risk inputs."""


@dataclass(frozen=True, slots=True)
class BanditPortfolioCandidate:
    """Decision-time expected net return and risk for one selectable strategy arm."""

    arm_id: str
    instrument_id: str
    correlation_cluster: str
    expected_net_alpha_bps: float
    volatility: float
    cvar_loss_bps: float
    risk_evidence_sha256: str
    available_at: datetime
    data_coverage_fraction: float = 1.0

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip() for value in
               (self.arm_id, self.instrument_id, self.correlation_cluster)):
            raise BanditPortfolioError("arm, instrument, and correlation cluster IDs are required")
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) for value in
               (self.expected_net_alpha_bps, self.volatility, self.cvar_loss_bps)):
            raise BanditPortfolioError("alpha, volatility, and CVaR inputs must be finite")
        if self.volatility <= 0 or self.cvar_loss_bps < 0:
            raise BanditPortfolioError("volatility must be positive and CVaR loss nonnegative")
        if _SHA256.fullmatch(self.risk_evidence_sha256) is None:
            raise BanditPortfolioError("risk evidence must be identified by lowercase SHA-256")
        if self.available_at.tzinfo is None or self.available_at.utcoffset() is None:
            raise BanditPortfolioError("risk evidence availability must be timezone-aware")
        if (isinstance(self.data_coverage_fraction, bool)
                or not isinstance(self.data_coverage_fraction, (int, float))
                or not math.isfinite(self.data_coverage_fraction)
                or not 0 <= self.data_coverage_fraction <= 1):
            raise BanditPortfolioError("risk data coverage must be a finite fraction in [0, 1]")
        object.__setattr__(self, "available_at", self.available_at.astimezone(timezone.utc))


@dataclass(frozen=True, slots=True)
class BanditPortfolioProjection:
    arm_weights: Mapping[str, float]
    cash_weight: float
    forecast_portfolio_volatility: float
    weighted_cvar_loss_bps: float
    cluster_weights: Mapping[str, float]
    limit_reasons: Mapping[str, tuple[str, ...]]
    allocation_sha256: str
    receipt_sha256: str
    physical_execution_authorized: bool = False


def project_bandit_portfolio(
    candidates: tuple[BanditPortfolioCandidate, ...],
    correlation_matrix: tuple[tuple[float, ...], ...],
    policy: RiskAllocationPolicy,
    *, decision_at: datetime, correlation_available_at: datetime,
    correlation_evidence_sha256: str,
) -> BanditPortfolioProjection:
    """Allocate correlated arms under shared name, cluster, gross, CVaR, and vol caps.

    Correlation matrix rows and columns must follow alphabetical arm ID order, matching
    the canonical allocator's contract. Arm alpha and CVaR use bps; volatility is a
    fractional return standard deviation. The result is an allocation proposal only.
    """
    if not isinstance(candidates, tuple) or not candidates or any(
        not isinstance(candidate, BanditPortfolioCandidate) for candidate in candidates
    ):
        raise BanditPortfolioError("typed nonempty candidate arm tuple is required")
    if len({candidate.arm_id for candidate in candidates}) != len(candidates):
        raise BanditPortfolioError("bandit arm IDs must be unique in a portfolio")
    if decision_at.tzinfo is None or decision_at.utcoffset() is None:
        raise BanditPortfolioError("decision_at must be timezone-aware")
    if correlation_available_at.tzinfo is None or correlation_available_at.utcoffset() is None:
        raise BanditPortfolioError("correlation evidence availability must be timezone-aware")
    decision_utc = decision_at.astimezone(timezone.utc)
    correlation_utc = correlation_available_at.astimezone(timezone.utc)
    if correlation_utc > decision_utc or any(
        candidate.available_at > decision_utc for candidate in candidates
    ):
        raise BanditPortfolioError("risk and correlation evidence must be available at decision time")
    if _SHA256.fullmatch(correlation_evidence_sha256) is None:
        raise BanditPortfolioError("correlation evidence must be identified by lowercase SHA-256")
    ordered = tuple(sorted(candidates, key=lambda candidate: candidate.arm_id))
    incomplete = tuple(candidate.arm_id for candidate in ordered
                       if candidate.data_coverage_fraction < 1.0)
    if incomplete:
        # Correlation/capacity projections are joint portfolio calculations. Do not
        # redistribute the missing arm's budget to surviving models when the joint
        # risk snapshot is incomplete; quarantine the whole proposal to CASH.
        zero_weights = {candidate.arm_id: 0.0 for candidate in ordered}
        clusters = {candidate.correlation_cluster: 0.0 for candidate in ordered}
        incomplete_reasons: dict[str, tuple[str, ...]] = {
            candidate.arm_id: ("PORTFOLIO_HALTED_FOR_INCOMPLETE_RISK_DATA",)
            for candidate in ordered
        }
        body = {
            "status": "NO_ALLOCATION_INCOMPLETE_PORTFOLIO_DATA",
            "decision_at": decision_utc.isoformat(),
            "correlation_available_at": correlation_utc.isoformat(),
            "correlation_evidence_sha256": correlation_evidence_sha256,
            "policy": {
                name: (dict(sorted(value.items())) if isinstance(value, Mapping) else value)
                for name, value in ((name, getattr(policy, name))
                                    for name in policy.__dataclass_fields__)
            },
            "incomplete_arms": incomplete,
            "candidate_inputs": [
                {name: (getattr(candidate, name).isoformat()
                        if name == "available_at" else getattr(candidate, name))
                 for name in candidate.__dataclass_fields__}
                for candidate in ordered
            ],
            "correlation_matrix": correlation_matrix,
            "physical_execution_authorized": False,
        }
        allocation_sha = hashlib.sha256(json.dumps(
            body, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode()).hexdigest()
        digest = hashlib.sha256(json.dumps(
            {**body, "allocation_sha256": allocation_sha, "cash_weight": 1.0,
             "arm_weights": zero_weights, "cluster_weights": clusters,
             "limit_reasons": incomplete_reasons},
            sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode()).hexdigest()
        return BanditPortfolioProjection(
            MappingProxyType(zero_weights), 1.0, 0.0, 0.0,
            MappingProxyType(clusters), MappingProxyType(incomplete_reasons), allocation_sha,
            digest, False,
        )
    sectors = {candidate.correlation_cluster for candidate in ordered}
    if sectors != set(policy.sector_caps):
        raise BanditPortfolioError("policy cluster caps must exactly cover candidate correlation clusters")
    canonical = tuple(
        CandidateRisk(
            candidate.arm_id, candidate.instrument_id, candidate.correlation_cluster,
            candidate.expected_net_alpha_bps, candidate.volatility, candidate.cvar_loss_bps,
        ) for candidate in ordered
    )
    try:
        allocation = allocate_with_risk_controls(canonical, correlation_matrix, policy)
    except RiskAllocatorError as exc:
        raise BanditPortfolioError(f"correlated bandit allocation failed closed: {exc}") from exc

    cluster_weights: dict[str, float] = {}
    for candidate in ordered:
        cluster_weights[candidate.correlation_cluster] = (
            cluster_weights.get(candidate.correlation_cluster, 0.0)
            + allocation.weights[candidate.arm_id]
        )
    reasons: dict[str, tuple[str, ...]] = {}
    for candidate in ordered:
        arm_reasons: list[str] = []
        same_instrument_weight = sum(
            allocation.weights[other.arm_id] for other in ordered
            if other.instrument_id == candidate.instrument_id
        )
        if math.isclose(same_instrument_weight, policy.max_single_name_fraction,
                        rel_tol=0.0, abs_tol=1e-8):
            arm_reasons.append("SINGLE_NAME_CONCENTRATION_CAP")
        cluster_cap = policy.sector_caps[candidate.correlation_cluster]
        if math.isclose(cluster_weights[candidate.correlation_cluster], cluster_cap,
                        rel_tol=0.0, abs_tol=1e-8):
            arm_reasons.append("CORRELATED_CLUSTER_CONCENTRATION_CAP")
        if math.isclose(sum(allocation.weights.values()), policy.max_invested_fraction,
                        rel_tol=0.0, abs_tol=1e-8):
            arm_reasons.append("PORTFOLIO_GROSS_EXPOSURE_CAP")
        if math.isclose(allocation.forecast_portfolio_volatility,
                        policy.target_portfolio_volatility, rel_tol=0.0, abs_tol=1e-8):
            arm_reasons.append("CORRELATED_PORTFOLIO_VOLATILITY_CAP")
        if not arm_reasons and allocation.weights[candidate.arm_id] == 0:
            arm_reasons.append("NO_POSITIVE_RISK_ADJUSTED_ALLOCATION")
        if arm_reasons:
            reasons[candidate.arm_id] = tuple(sorted(arm_reasons))
    allocation_sha = allocation.report_hash
    body = {
        "allocation_sha256": allocation_sha,
        "decision_at": decision_utc.isoformat(),
        "correlation_available_at": correlation_utc.isoformat(),
        "correlation_evidence_sha256": correlation_evidence_sha256,
        "candidate_inputs": [
            {name: (getattr(candidate, name).isoformat()
                    if name == "available_at" else getattr(candidate, name))
             for name in candidate.__dataclass_fields__}
            for candidate in ordered
        ],
        "correlation_matrix": correlation_matrix,
        "policy": {
            name: (dict(sorted(value.items())) if isinstance(value, Mapping) else value)
            for name, value in ((name, getattr(policy, name)) for name in policy.__dataclass_fields__)
        },
        "arm_weights": dict(allocation.weights),
        "cash_weight": allocation.cash_weight,
        "forecast_portfolio_volatility": allocation.forecast_portfolio_volatility,
        "weighted_cvar_loss_bps": allocation.weighted_cvar_loss,
        "cluster_weights": cluster_weights,
        "limit_reasons": reasons,
        "physical_execution_authorized": False,
    }
    digest = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return BanditPortfolioProjection(
        MappingProxyType(dict(allocation.weights)), allocation.cash_weight,
        allocation.forecast_portfolio_volatility, allocation.weighted_cvar_loss,
        MappingProxyType(cluster_weights), MappingProxyType(reasons), allocation_sha,
        digest, False,
    )


__all__ = [
    "BanditPortfolioCandidate", "BanditPortfolioError", "BanditPortfolioProjection",
    "project_bandit_portfolio",
]
