"""Evaluate candidate value conditional on the already accepted portfolio book."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class PortfolioMarginalError(ValueError):
    """Portfolio comparison is not aligned, cost-reconciled, or properly evidenced."""


class PortfolioMarginalStatus(StrEnum):
    INCREMENTAL_VALUE = "INCREMENTAL_VALUE"
    NO_INCREMENTAL_VALUE = "NO_INCREMENTAL_VALUE"
    RISK_LIMIT_BREACH = "RISK_LIMIT_BREACH"
    INCONCLUSIVE = "INCONCLUSIVE"


def _sha(value: str, name: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise PortfolioMarginalError(f"{name} must be lowercase SHA-256")


def _finite(value: float, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise PortfolioMarginalError(f"{name} must be finite")


@dataclass(frozen=True, slots=True)
class PortfolioExposure:
    instrument_id: str
    weight: float
    accepted: bool

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, str) or not self.instrument_id.strip():
            raise PortfolioMarginalError("portfolio exposure requires an instrument ID")
        _finite(self.weight, "portfolio exposure weight")
        if self.weight == 0:
            raise PortfolioMarginalError("zero-weight exposures must be omitted")
        if type(self.accepted) is not bool:
            raise PortfolioMarginalError("exposure acceptance status must be boolean")


@dataclass(frozen=True, slots=True)
class PortfolioOutcomeBar:
    at: datetime
    base_gross_return: float
    base_costs: float
    combined_gross_return: float
    combined_costs: float

    def __post_init__(self) -> None:
        if not isinstance(self.at, datetime) or self.at.tzinfo is None or self.at.utcoffset() is None:
            raise PortfolioMarginalError("portfolio outcome time must be timezone-aware")
        for value, name in ((self.base_gross_return, "base gross return"),
                            (self.base_costs, "base costs"),
                            (self.combined_gross_return, "combined gross return"),
                            (self.combined_costs, "combined costs")):
            _finite(value, name)
        if self.base_costs < 0 or self.combined_costs < 0:
            raise PortfolioMarginalError("portfolio trading costs cannot be negative")


@dataclass(frozen=True, slots=True)
class PortfolioMarginalReport:
    candidate_instrument_id: str
    accepted_exposure_ids: tuple[str, ...]
    observations: int
    base_mean_net_return: float
    combined_mean_net_return: float
    marginal_mean_net_return: float
    marginal_net_return_ci95: tuple[float, float]
    base_volatility: float
    combined_volatility: float
    base_max_drawdown: float
    combined_max_drawdown: float
    base_mean_utility: float
    combined_mean_utility: float
    marginal_utility: float
    marginal_utility_ci95: tuple[float, float]
    risk_aversion: float
    maximum_drawdown: float
    status: PortfolioMarginalStatus
    evidence_sha256: str
    report_sha256: str

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.strategy_portfolio_marginal.v1",
            "candidate_instrument_id": self.candidate_instrument_id,
            "accepted_exposure_ids": list(self.accepted_exposure_ids),
            "observations": self.observations,
            "base_mean_net_return": self.base_mean_net_return,
            "combined_mean_net_return": self.combined_mean_net_return,
            "marginal_mean_net_return": self.marginal_mean_net_return,
            "marginal_net_return_ci95": list(self.marginal_net_return_ci95),
            "base_volatility": self.base_volatility,
            "combined_volatility": self.combined_volatility,
            "base_max_drawdown": self.base_max_drawdown,
            "combined_max_drawdown": self.combined_max_drawdown,
            "base_mean_utility": self.base_mean_utility,
            "combined_mean_utility": self.combined_mean_utility,
            "marginal_utility": self.marginal_utility,
            "marginal_utility_ci95": list(self.marginal_utility_ci95),
            "risk_aversion": self.risk_aversion,
            "maximum_drawdown": self.maximum_drawdown,
            "status": self.status.value,
            "evidence_sha256": self.evidence_sha256,
        }

    def verify_hash(self) -> bool:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest() == self.report_sha256


def _nw_interval(values: tuple[float, ...]) -> tuple[float, float]:
    n = len(values)
    mean = math.fsum(values) / n
    centered = tuple(value - mean for value in values)
    lags = min(5, n // 4)
    variance = math.fsum(value * value for value in centered) / n
    for lag in range(1, lags + 1):
        covariance = math.fsum(centered[i] * centered[i - lag] for i in range(lag, n)) / n
        variance += 2 * (1 - lag / (lags + 1)) * covariance
    se = math.sqrt(max(0.0, variance) / n)
    return mean - 1.96 * se, mean + 1.96 * se


def _volatility(values: tuple[float, ...]) -> float:
    if len(values) < 2:
        return 0.0
    mean = math.fsum(values) / len(values)
    return math.sqrt(math.fsum((value - mean) ** 2 for value in values) / (len(values) - 1))


def _max_drawdown(values: tuple[float, ...]) -> float:
    wealth, peak, worst = 1.0, 1.0, 0.0
    for value in values:
        wealth *= 1 + value
        peak = max(peak, wealth)
        if peak > 0:
            worst = max(worst, (peak - wealth) / peak)
    return worst


def evaluate_portfolio_marginal_value(
    *,
    existing_accepted_exposures: tuple[PortfolioExposure, ...],
    candidate_exposure: PortfolioExposure,
    outcomes: tuple[PortfolioOutcomeBar, ...],
    as_of: datetime,
    candidate_manifest_sha256: str,
    existing_book_sha256: str,
    outcome_manifest_sha256: str,
    cost_model_sha256: str,
    evaluation_protocol_sha256: str,
    risk_aversion: float,
    maximum_gross_exposure: float = 1.0,
    maximum_drawdown: float = 0.25,
    minimum_observations: int = 30,
    minimum_marginal_utility: float = 0.0,
) -> PortfolioMarginalReport:
    """Compare actual portfolio with/without the candidate on matched net outcomes.

    Candidate value is measured against the already accepted exposure book. Utility uses
    a preregistered mean-variance form, while net alpha, volatility, and drawdown are
    reported separately so risk-adjusted utility cannot be mistaken for economic alpha.
    """
    if not isinstance(candidate_exposure, PortfolioExposure) or candidate_exposure.accepted:
        raise PortfolioMarginalError("candidate exposure must be typed and not yet accepted")
    if not isinstance(existing_accepted_exposures, tuple) or not existing_accepted_exposures:
        raise PortfolioMarginalError("existing accepted exposures are required")
    if any(not isinstance(row, PortfolioExposure) or not row.accepted
           for row in existing_accepted_exposures):
        raise PortfolioMarginalError("base book must contain only already accepted exposures")
    ids = tuple(row.instrument_id for row in existing_accepted_exposures)
    if len(set(ids)) != len(ids) or candidate_exposure.instrument_id in ids:
        raise PortfolioMarginalError("existing and candidate exposure identities must be unique")
    _finite(risk_aversion, "risk aversion")
    _finite(maximum_gross_exposure, "maximum gross exposure")
    _finite(maximum_drawdown, "maximum drawdown")
    _finite(minimum_marginal_utility, "minimum marginal utility")
    if risk_aversion < 0 or maximum_gross_exposure <= 0 or not 0 < maximum_drawdown < 1:
        raise PortfolioMarginalError("portfolio risk controls are outside their valid ranges")
    if type(minimum_observations) is not int or minimum_observations < 3:
        raise PortfolioMarginalError("minimum observations must be an integer of at least three")
    if not isinstance(as_of, datetime) or as_of.tzinfo is None or as_of.utcoffset() is None:
        raise PortfolioMarginalError("portfolio as_of must be timezone-aware")
    if not isinstance(outcomes, tuple) or len(outcomes) < 2 or any(not isinstance(row, PortfolioOutcomeBar) for row in outcomes):
        raise PortfolioMarginalError("portfolio comparison requires typed chronological outcomes")
    if any(left.at >= right.at for left, right in zip(outcomes, outcomes[1:])):
        raise PortfolioMarginalError("portfolio outcomes must be strictly chronological")
    if outcomes[0].at <= as_of:
        raise PortfolioMarginalError("marginal portfolio outcomes must follow the frozen decision cutoff")
    gross_exposure = math.fsum(abs(row.weight) for row in existing_accepted_exposures) + abs(candidate_exposure.weight)
    if gross_exposure > maximum_gross_exposure + 1e-12:
        raise PortfolioMarginalError("combined portfolio exceeds its frozen gross exposure limit")
    for value, name in ((candidate_manifest_sha256, "candidate manifest hash"),
                        (existing_book_sha256, "accepted book hash"),
                        (outcome_manifest_sha256, "outcome manifest hash"),
                        (cost_model_sha256, "cost model hash"),
                        (evaluation_protocol_sha256, "evaluation protocol hash")):
        _sha(value, name)

    base = tuple(row.base_gross_return - row.base_costs for row in outcomes)
    combined = tuple(row.combined_gross_return - row.combined_costs for row in outcomes)
    marginal = tuple(new - old for new, old in zip(combined, base, strict=True))
    utility_delta = tuple(
        (new - risk_aversion * new * new / 2)
        - (old - risk_aversion * old * old / 2)
        for old, new in zip(base, combined, strict=True)
    )
    base_utility = tuple(value - risk_aversion * value * value / 2 for value in base)
    combined_utility = tuple(value - risk_aversion * value * value / 2 for value in combined)
    marginal_ci = _nw_interval(marginal)
    utility_ci = _nw_interval(utility_delta)
    base_mdd, combined_mdd = _max_drawdown(base), _max_drawdown(combined)
    if combined_mdd > maximum_drawdown:
        status = PortfolioMarginalStatus.RISK_LIMIT_BREACH
    elif len(outcomes) < minimum_observations:
        status = PortfolioMarginalStatus.INCONCLUSIVE
    elif utility_ci[0] > minimum_marginal_utility:
        status = PortfolioMarginalStatus.INCREMENTAL_VALUE
    elif utility_ci[1] <= minimum_marginal_utility:
        status = PortfolioMarginalStatus.NO_INCREMENTAL_VALUE
    else:
        status = PortfolioMarginalStatus.INCONCLUSIVE
    evidence = {
        "candidate_manifest_sha256": candidate_manifest_sha256,
        "existing_book_sha256": existing_book_sha256,
        "outcome_manifest_sha256": outcome_manifest_sha256,
        "cost_model_sha256": cost_model_sha256,
        "evaluation_protocol_sha256": evaluation_protocol_sha256,
        "as_of": as_of.isoformat(), "risk_aversion": risk_aversion,
        "existing_exposures": [{"instrument_id": row.instrument_id, "weight": row.weight,
                                 "accepted": row.accepted} for row in existing_accepted_exposures],
        "candidate_exposure": {"instrument_id": candidate_exposure.instrument_id,
                               "weight": candidate_exposure.weight,
                               "accepted": candidate_exposure.accepted},
        "outcomes": [{"at": row.at.isoformat(), "base_gross": row.base_gross_return,
                      "base_costs": row.base_costs, "combined_gross": row.combined_gross_return,
                      "combined_costs": row.combined_costs} for row in outcomes],
    }
    evidence_hash = hashlib.sha256(json.dumps(evidence, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    report = PortfolioMarginalReport(candidate_exposure.instrument_id, ids, len(outcomes),
        math.fsum(base) / len(base), math.fsum(combined) / len(combined),
        math.fsum(marginal) / len(marginal), marginal_ci, _volatility(base), _volatility(combined),
        base_mdd, combined_mdd, math.fsum(base_utility) / len(base_utility),
        math.fsum(combined_utility) / len(combined_utility),
        math.fsum(utility_delta) / len(utility_delta), utility_ci, risk_aversion,
        maximum_drawdown, status, evidence_hash, "")
    report_hash = hashlib.sha256(json.dumps(report.body(), sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return PortfolioMarginalReport(report.candidate_instrument_id, report.accepted_exposure_ids,
        report.observations, report.base_mean_net_return, report.combined_mean_net_return,
        report.marginal_mean_net_return, report.marginal_net_return_ci95, report.base_volatility,
        report.combined_volatility, report.base_max_drawdown, report.combined_max_drawdown,
        report.base_mean_utility, report.combined_mean_utility, report.marginal_utility,
        report.marginal_utility_ci95, report.risk_aversion, report.maximum_drawdown,
        report.status, evidence_hash, report_hash)


__all__ = ["PortfolioExposure", "PortfolioMarginalError", "PortfolioMarginalReport",
           "PortfolioMarginalStatus", "PortfolioOutcomeBar", "evaluate_portfolio_marginal_value"]
