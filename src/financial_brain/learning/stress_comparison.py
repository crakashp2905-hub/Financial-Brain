"""Common deterministic stress-matrix comparison for four policy archetypes.

This module compares supplied, frozen policy decisions on identical explicitly synthetic
scenario returns. It is a reproducible sensitivity analysis, not a market forecast, a backtest,
or evidence that any policy is profitable. Policy generation, historical scenario calibration,
and promotion remain outside this contract.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Mapping


class StressComparisonError(ValueError):
    """Invalid scenario matrix, policy decision, or comparison evidence."""


class PolicyFamily(StrEnum):
    FIXED_CHAMPION = "FIXED_CHAMPION"
    ONLINE_BANDIT = "ONLINE_BANDIT"
    META_LEARNER = "META_LEARNER"
    REGIME_ROUTER = "REGIME_ROUTER"


REQUIRED_POLICY_FAMILIES = frozenset(PolicyFamily)


def _sha256(value: str, name: str) -> str:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise StressComparisonError(f"{name} must be a lowercase SHA-256 digest")
    return value


@dataclass(frozen=True, slots=True)
class StressCase:
    """One explicitly synthetic, shared market shock with simple returns and cost."""

    case_id: str
    simple_returns: Mapping[str, float]
    round_trip_cost_bps: float
    liquidity_multiplier: float = 1.0

    def __post_init__(self) -> None:
        if not self.case_id.strip() or not self.simple_returns:
            raise StressComparisonError("stress case ID and instrument returns are required")
        if any(not key.strip() for key in self.simple_returns):
            raise StressComparisonError("stress-case instruments cannot be blank")
        if any(not math.isfinite(value) or value < -1.0 for value in self.simple_returns.values()):
            raise StressComparisonError("simple returns must be finite and at least -100%")
        if not math.isfinite(self.round_trip_cost_bps) or self.round_trip_cost_bps < 0:
            raise StressComparisonError("round-trip cost must be finite and non-negative")
        if not math.isfinite(self.liquidity_multiplier) or not 0 <= self.liquidity_multiplier <= 1:
            raise StressComparisonError("liquidity multiplier must be in [0, 1]")
        object.__setattr__(self, "simple_returns", MappingProxyType(dict(self.simple_returns)))


@dataclass(frozen=True, slots=True)
class FrozenStressMatrix:
    """Versioned synthetic shock set; all policy families receive every case."""

    matrix_id: str
    source_description: str
    source_sha256: str
    cases: tuple[StressCase, ...]
    synthetic: bool = True
    matrix_sha256: str = ""

    def __post_init__(self) -> None:
        if not self.matrix_id.strip() or not self.source_description.strip():
            raise StressComparisonError("matrix identity and source description are required")
        _sha256(self.source_sha256, "source_sha256")
        if self.synthetic is not True:
            raise StressComparisonError("this evaluator accepts synthetic stress matrices only")
        if len(self.cases) < 2 or len({case.case_id for case in self.cases}) != len(self.cases):
            raise StressComparisonError("at least two uniquely named stress cases are required")
        instruments = set(self.cases[0].simple_returns)
        if any(set(case.simple_returns) != instruments for case in self.cases):
            raise StressComparisonError("each case must cover the same frozen instrument universe")
        payload = {
            "matrix_id": self.matrix_id,
            "source_description": self.source_description,
            "source_sha256": self.source_sha256,
            "synthetic": True,
            "cases": [{"case_id": case.case_id,
                       "simple_returns": dict(sorted(case.simple_returns.items())),
                       "round_trip_cost_bps": case.round_trip_cost_bps,
                       "liquidity_multiplier": case.liquidity_multiplier}
                      for case in sorted(self.cases, key=lambda row: row.case_id)],
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                           allow_nan=False).encode()).hexdigest()
        if self.matrix_sha256 and self.matrix_sha256 != digest:
            raise StressComparisonError("matrix hash does not match the frozen scenarios")
        object.__setattr__(self, "matrix_sha256", digest)


@dataclass(frozen=True, slots=True)
class PolicyExposure:
    """A policy's signed portfolio weights on one stress case."""

    policy: PolicyFamily
    case_id: str
    policy_version_sha256: str
    weights: Mapping[str, float]

    def __post_init__(self) -> None:
        if not self.case_id.strip() or not self.weights:
            raise StressComparisonError("policy case ID and exposures are required")
        _sha256(self.policy_version_sha256, "policy_version_sha256")
        if any(not key.strip() or not math.isfinite(value) or abs(value) > 1
               for key, value in self.weights.items()):
            raise StressComparisonError("weights must be finite signed fractions in [-1, 1]")
        object.__setattr__(self, "weights", MappingProxyType(dict(self.weights)))


@dataclass(frozen=True, slots=True)
class PolicyCaseResult:
    policy: PolicyFamily
    case_id: str
    gross_exposure_fraction: float
    net_return_fraction: float
    net_pnl: float
    execution_cost: float


@dataclass(frozen=True, slots=True)
class PolicyStressSummary:
    policy: PolicyFamily
    cases: tuple[PolicyCaseResult, ...]
    worst_net_pnl: float
    worst_case_id: str
    mean_net_pnl: float
    matrix_sha256: str
    policy_version_sha256: str


@dataclass(frozen=True, slots=True)
class StressComparisonReport:
    starting_equity: float
    matrix_id: str
    matrix_sha256: str
    synthetic: bool
    results: Mapping[PolicyFamily, PolicyStressSummary]
    report_sha256: str


def compare_policies_on_stress_matrix(
    *, matrix: FrozenStressMatrix, decisions: tuple[PolicyExposure, ...],
    starting_equity: float, max_gross_exposure_fraction: float = 1.0,
) -> StressComparisonReport:
    """Score four frozen policies on the same cases with identical cost assumptions.

    Decisions must form a complete Cartesian product of policy families and stress cases;
    missing scenarios cannot be dropped to improve a policy's score. Gross exposure and
    starting capital are bounded. Returns/costs are computed case-wise and must not be
    interpreted as a chronological equity curve or inferential statistic.
    """
    if not math.isfinite(starting_equity) or starting_equity <= 0:
        raise StressComparisonError("starting equity must be finite and positive")
    if (not math.isfinite(max_gross_exposure_fraction)
            or not 0 < max_gross_exposure_fraction <= 1):
        raise StressComparisonError("gross exposure cap must be in (0, 1]")
    expected = {(policy, case.case_id) for policy in REQUIRED_POLICY_FAMILIES
                for case in matrix.cases}
    observed = {(row.policy, row.case_id) for row in decisions}
    if len(observed) != len(decisions) or observed != expected:
        raise StressComparisonError("decisions must cover every policy/case pair exactly once")
    versions: dict[PolicyFamily, set[str]] = {policy: set() for policy in REQUIRED_POLICY_FAMILIES}
    case_by_id = {case.case_id: case for case in matrix.cases}
    by_policy: dict[PolicyFamily, list[PolicyCaseResult]] = {p: [] for p in REQUIRED_POLICY_FAMILIES}
    for decision in decisions:
        case = case_by_id[decision.case_id]
        versions[decision.policy].add(decision.policy_version_sha256)
        if set(decision.weights) - set(case.simple_returns):
            raise StressComparisonError("policy exposure references an instrument outside the matrix")
        gross = sum(abs(weight) for weight in decision.weights.values())
        if gross > max_gross_exposure_fraction + 1e-12:
            raise StressComparisonError("policy exposure exceeds the common gross-exposure cap")
        gross_return = sum(weight * case.simple_returns[instrument]
                           for instrument, weight in decision.weights.items())
        exposed = sum(abs(weight) for weight in decision.weights.values())
        cost = starting_equity * exposed * case.round_trip_cost_bps / 10_000
        # Thin liquidity increases effective costs and prevents exposure from silently
        # receiving the same execution quality as a liquid scenario.
        effective_cost = cost / max(case.liquidity_multiplier, 0.05)
        net_pnl = starting_equity * gross_return - effective_cost
        by_policy[decision.policy].append(PolicyCaseResult(
            decision.policy, case.case_id, gross, net_pnl / starting_equity,
            net_pnl, effective_cost))
    if any(len(items) != 1 for items in versions.values()):
        raise StressComparisonError("each policy must use one frozen version across all cases")
    summaries: dict[PolicyFamily, PolicyStressSummary] = {}
    for policy, rows in by_policy.items():
        ordered = tuple(sorted(rows, key=lambda row: row.case_id))
        worst = min(ordered, key=lambda row: (row.net_pnl, row.case_id))
        summaries[policy] = PolicyStressSummary(
            policy, ordered, worst.net_pnl, worst.case_id,
            sum(row.net_pnl for row in ordered) / len(ordered), matrix.matrix_sha256,
            next(iter(versions[policy])))
    payload = {
        "starting_equity": starting_equity,
        "matrix_id": matrix.matrix_id,
        "matrix_sha256": matrix.matrix_sha256,
        "synthetic": True,
        "policies": {policy.value: {
            "policy_version_sha256": summary.policy_version_sha256,
            "cases": [{"case_id": row.case_id,
                       "gross_exposure_fraction": row.gross_exposure_fraction,
                       "net_return_fraction": row.net_return_fraction,
                       "net_pnl": row.net_pnl,
                       "execution_cost": row.execution_cost}
                      for row in summary.cases]}
            for policy, summary in sorted(summaries.items(), key=lambda item: item[0].value)},
    }
    report_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                             allow_nan=False).encode()).hexdigest()
    return StressComparisonReport(starting_equity, matrix.matrix_id, matrix.matrix_sha256,
                                  True, MappingProxyType(summaries), report_hash)


__all__ = ["FrozenStressMatrix", "PolicyCaseResult", "PolicyExposure", "PolicyFamily",
           "PolicyStressSummary", "StressComparisonError", "StressComparisonReport",
           "StressCase", "compare_policies_on_stress_matrix"]
