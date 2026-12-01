"""Fail-closed portfolio-wide hard constraints evaluated before reward scoring."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation


class PortfolioPolicyError(ValueError):
    """Portfolio policy or risk snapshot is invalid or not fully evidenced."""


def _number(value: Decimal | str | int, field: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise PortfolioPolicyError(f"{field} must be decimal") from exc
    if not result.is_finite():
        raise PortfolioPolicyError(f"{field} must be finite")
    return result


def _nonnegative(value: Decimal, field: str) -> None:
    if value < 0:
        raise PortfolioPolicyError(f"{field} must be non-negative")


@dataclass(frozen=True, slots=True)
class PortfolioRiskSnapshot:
    snapshot_id: str
    drawdown_fraction: Decimal | None
    cvar_loss_fraction: Decimal | None
    gross_exposure_fraction: Decimal | None
    net_exposure_fraction: Decimal | None
    turnover_fraction: Decimal | None
    concentration_fraction: Decimal | None
    margin_utilization_fraction: Decimal | None
    liquidity_coverage_fraction: Decimal | None
    as_of_utc: str
    evidence_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.snapshot_id, str) or not self.snapshot_id.strip():
            raise PortfolioPolicyError("risk snapshot ID is required")
        if not isinstance(self.as_of_utc, str) or not self.as_of_utc.strip():
            raise PortfolioPolicyError("risk snapshot timestamp is required")
        try:
            parsed_time = datetime.fromisoformat(self.as_of_utc.replace("Z", "+00:00"))
        except ValueError as exc:
            raise PortfolioPolicyError("risk snapshot timestamp must be ISO-8601") from exc
        if parsed_time.tzinfo is None or parsed_time.utcoffset() is None:
            raise PortfolioPolicyError("risk snapshot timestamp must be timezone-aware")
        fields = (
            "drawdown_fraction", "cvar_loss_fraction", "gross_exposure_fraction",
            "net_exposure_fraction", "turnover_fraction", "concentration_fraction",
            "margin_utilization_fraction", "liquidity_coverage_fraction",
        )
        for name in fields:
            value = getattr(self, name)
            if value is not None:
                parsed = _number(value, name)
                _nonnegative(parsed, name)
                object.__setattr__(self, name, parsed)
        if (not isinstance(self.evidence_sha256, str) or len(self.evidence_sha256) != 64
                or any(char not in "0123456789abcdef" for char in self.evidence_sha256)):
            raise PortfolioPolicyError("risk snapshot evidence SHA-256 is required")


@dataclass(frozen=True, slots=True)
class FrozenPortfolioPolicy:
    policy_id: str
    max_drawdown_fraction: Decimal
    max_cvar_loss_fraction: Decimal
    max_gross_exposure_fraction: Decimal
    max_net_exposure_fraction: Decimal
    max_turnover_fraction: Decimal
    max_concentration_fraction: Decimal
    max_margin_utilization_fraction: Decimal
    min_liquidity_coverage_fraction: Decimal
    version: str
    policy_sha256: str

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip()
               for value in (self.policy_id, self.version)):
            raise PortfolioPolicyError("policy ID and version are required")
        limits = (
            "max_drawdown_fraction", "max_cvar_loss_fraction", "max_gross_exposure_fraction",
            "max_net_exposure_fraction", "max_turnover_fraction", "max_concentration_fraction",
            "max_margin_utilization_fraction", "min_liquidity_coverage_fraction",
        )
        for name in limits:
            parsed = _number(getattr(self, name), name)
            _nonnegative(parsed, name)
            object.__setattr__(self, name, parsed)
        if (not isinstance(self.policy_sha256, str) or len(self.policy_sha256) != 64
                or any(char not in "0123456789abcdef" for char in self.policy_sha256)):
            raise PortfolioPolicyError("frozen policy SHA-256 is required")


@dataclass(frozen=True, slots=True)
class PortfolioPolicyDecision:
    policy_id: str
    policy_version: str
    snapshot_id: str
    passed: bool
    missing_metrics: tuple[str, ...]
    violations: tuple[str, ...]
    decision_sha256: str

    @property
    def reward_eligible(self) -> bool:
        return self.passed and not self.missing_metrics and not self.violations


def evaluate_portfolio_policy(*, policy: FrozenPortfolioPolicy,
                              snapshot: PortfolioRiskSnapshot) -> PortfolioPolicyDecision:
    """Evaluate proposed portfolio risk before any reward optimization.

    All measurements are post-action projected portfolio values. Missing values
    are explicit fail-closed blockers, never interpreted as zero risk.
    """
    if not isinstance(policy, FrozenPortfolioPolicy) or not isinstance(snapshot, PortfolioRiskSnapshot):
        raise PortfolioPolicyError("evaluation requires a frozen policy and typed risk snapshot")
    upper_bounds = (
        ("drawdown_fraction", policy.max_drawdown_fraction),
        ("cvar_loss_fraction", policy.max_cvar_loss_fraction),
        ("gross_exposure_fraction", policy.max_gross_exposure_fraction),
        ("net_exposure_fraction", policy.max_net_exposure_fraction),
        ("turnover_fraction", policy.max_turnover_fraction),
        ("concentration_fraction", policy.max_concentration_fraction),
        ("margin_utilization_fraction", policy.max_margin_utilization_fraction),
    )
    missing: list[str] = []
    violations: list[str] = []
    values: dict[str, str | None] = {}
    for metric, limit in upper_bounds:
        value = getattr(snapshot, metric)
        values[metric] = None if value is None else str(value)
        if value is None:
            missing.append(metric)
        elif value > limit:
            violations.append(metric)
    liquidity = snapshot.liquidity_coverage_fraction
    values["liquidity_coverage_fraction"] = None if liquidity is None else str(liquidity)
    if liquidity is None:
        missing.append("liquidity_coverage_fraction")
    elif liquidity < policy.min_liquidity_coverage_fraction:
        violations.append("liquidity_coverage_fraction")
    body = {
        "schema": "fb.learning.portfolio_policy_decision.v1",
        "policy_id": policy.policy_id, "policy_version": policy.version,
        "policy_sha256": policy.policy_sha256,
        "snapshot_id": snapshot.snapshot_id, "snapshot_sha256": snapshot.evidence_sha256,
        "as_of_utc": snapshot.as_of_utc,
        "values": values, "missing_metrics": sorted(missing),
        "violations": sorted(violations),
        "reward_eligible": not missing and not violations,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode()).hexdigest()
    return PortfolioPolicyDecision(policy.policy_id, policy.version, snapshot.snapshot_id,
                                   not missing and not violations, tuple(sorted(missing)),
                                   tuple(sorted(violations)), digest)
