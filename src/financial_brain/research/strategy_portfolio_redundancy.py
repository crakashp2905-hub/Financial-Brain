"""Detect overlapping strategy alpha after market, sector, and turnover adjustment."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime

import numpy as np


class PortfolioRedundancyError(ValueError):
    """Portfolio alpha comparison is unaligned, underdetermined, or lacks evidence."""


def _sha(value: str, name: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise PortfolioRedundancyError(f"{name} must be lowercase SHA-256")


def _finite(value: float, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise PortfolioRedundancyError(f"{name} must be finite")


@dataclass(frozen=True, slots=True)
class StrategyReturnPoint:
    decision_at: datetime
    outcome_available_at: datetime
    net_return: float
    turnover: float
    market_return: float
    sector_return: float

    def __post_init__(self) -> None:
        for value, name in ((self.decision_at, "decision time"),
                            (self.outcome_available_at, "outcome availability time")):
            if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
                raise PortfolioRedundancyError(f"{name} must be timezone-aware")
        if self.outcome_available_at <= self.decision_at:
            raise PortfolioRedundancyError("net return outcome must follow the decision")
        for number, name in ((self.net_return, "net strategy return"),
                             (self.turnover, "turnover"),
                             (self.market_return, "market factor return"),
                             (self.sector_return, "sector factor return")):
            _finite(number, name)
        if self.turnover < 0:
            raise PortfolioRedundancyError("turnover cannot be negative")


@dataclass(frozen=True, slots=True)
class PortfolioAlphaRedundancyReport:
    candidate_id: str
    accepted_strategy_id: str
    observations: int
    raw_return_correlation: float
    turnover_adjusted_residual_correlation: float
    candidate_factor_betas: tuple[float, float, float]
    accepted_factor_betas: tuple[float, float, float]
    factor_beta_distances: tuple[float, float, float]
    common_market_and_sector_exposure: bool
    alpha_duplicate: bool
    shared_factor_overlap: bool
    duplicate_reasons: tuple[str, ...]
    decision_cutoff: datetime
    evidence_sha256: str
    report_sha256: str

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.strategy_portfolio_alpha_redundancy.v1",
            "candidate_id": self.candidate_id,
            "accepted_strategy_id": self.accepted_strategy_id,
            "observations": self.observations,
            "raw_return_correlation": self.raw_return_correlation,
            "turnover_adjusted_residual_correlation": self.turnover_adjusted_residual_correlation,
            "candidate_factor_betas": list(self.candidate_factor_betas),
            "accepted_factor_betas": list(self.accepted_factor_betas),
            "factor_beta_distances": list(self.factor_beta_distances),
            "common_market_and_sector_exposure": self.common_market_and_sector_exposure,
            "alpha_duplicate": self.alpha_duplicate,
            "shared_factor_overlap": self.shared_factor_overlap,
            "duplicate_reasons": list(self.duplicate_reasons),
            "decision_cutoff": self.decision_cutoff.isoformat(),
            "evidence_sha256": self.evidence_sha256,
        }

    def verify_hash(self) -> bool:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest() == self.report_sha256


def _fit(values: np.ndarray, factors: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    design = np.column_stack((np.ones(len(factors)), factors))
    coefficients, _, rank, _ = np.linalg.lstsq(design, values, rcond=None)
    if rank != design.shape[1]:
        raise PortfolioRedundancyError("market, sector, and turnover factors are rank deficient")
    return coefficients, values - design @ coefficients


def _correlation(left: np.ndarray, right: np.ndarray) -> float:
    if left.std(ddof=1) == 0 or right.std(ddof=1) == 0:
        raise PortfolioRedundancyError("correlation is undefined for constant strategy residuals")
    value = float(np.corrcoef(left, right)[0, 1])
    if not math.isfinite(value):
        raise PortfolioRedundancyError("strategy residual correlation is not finite")
    return max(-1.0, min(1.0, value))


def compare_portfolio_alpha_redundancy(
    *,
    candidate_id: str,
    accepted_strategy_id: str,
    candidate: tuple[StrategyReturnPoint, ...],
    accepted: tuple[StrategyReturnPoint, ...],
    decision_cutoff: datetime,
    candidate_run_sha256: str,
    accepted_run_sha256: str,
    factor_manifest_sha256: str,
    cost_model_sha256: str,
    correlation_threshold: float = 0.8,
    factor_exposure_tolerance: float = 0.25,
    minimum_observations: int = 30,
) -> PortfolioAlphaRedundancyReport:
    """Regress net returns on market/sector/turnover, then compare residual alpha paths."""
    if (not isinstance(candidate_id, str) or not candidate_id.strip()
            or not isinstance(accepted_strategy_id, str) or not accepted_strategy_id.strip()
            or candidate_id == accepted_strategy_id):
        raise PortfolioRedundancyError("candidate and accepted strategy IDs must be distinct")
    for value, name in ((candidate_run_sha256, "candidate run hash"),
                        (accepted_run_sha256, "accepted run hash"),
                        (factor_manifest_sha256, "factor data manifest hash"),
                        (cost_model_sha256, "cost model hash")):
        _sha(value, name)
    if not isinstance(decision_cutoff, datetime) or decision_cutoff.tzinfo is None:
        raise PortfolioRedundancyError("decision cutoff must be timezone-aware")
    for number, name in ((correlation_threshold, "correlation threshold"),
                         (factor_exposure_tolerance, "factor exposure tolerance")):
        _finite(number, name)
    if not 0 < correlation_threshold <= 1 or factor_exposure_tolerance < 0:
        raise PortfolioRedundancyError("correlation/exposure threshold is invalid")
    if type(minimum_observations) is not int or minimum_observations < 10:
        raise PortfolioRedundancyError("minimum observations must be an integer of at least ten")
    if (not isinstance(candidate, tuple) or not isinstance(accepted, tuple)
            or len(candidate) != len(accepted) or len(candidate) < minimum_observations
            or any(not isinstance(row, StrategyReturnPoint) for row in (*candidate, *accepted))):
        raise PortfolioRedundancyError("strategy histories must be aligned typed tuples above the sample floor")
    if any(left.decision_at >= right.decision_at for left, right in zip(candidate, candidate[1:])):
        raise PortfolioRedundancyError("candidate observations must be chronological")
    if any(left.decision_at >= right.decision_at for left, right in zip(accepted, accepted[1:])):
        raise PortfolioRedundancyError("accepted observations must be chronological")
    if tuple(row.decision_at for row in candidate) != tuple(row.decision_at for row in accepted):
        raise PortfolioRedundancyError("candidate and accepted strategy histories need exact matched periods")
    if any(row.outcome_available_at > decision_cutoff for row in (*candidate, *accepted)):
        raise PortfolioRedundancyError("all net outcome evidence must be available by the audit cutoff")

    factors = np.asarray([(row.market_return, row.sector_return, row.turnover)
                          for row in candidate], dtype=float)
    candidate_returns = np.asarray([row.net_return for row in candidate], dtype=float)
    accepted_returns = np.asarray([row.net_return for row in accepted], dtype=float)
    if not np.isfinite(factors).all() or not np.isfinite(candidate_returns).all() or not np.isfinite(accepted_returns).all():
        raise PortfolioRedundancyError("return and factor evidence must be finite")
    if any((left.market_return, left.sector_return) != (right.market_return, right.sector_return)
           for left, right in zip(candidate, accepted, strict=True)):
        raise PortfolioRedundancyError("factor observations must match exactly between strategies")
    factor_turnover = np.column_stack((factors[:, 0], factors[:, 1],
        np.asarray([row.turnover for row in accepted], dtype=float)))
    candidate_betas, candidate_residuals = _fit(candidate_returns, factors)
    accepted_betas, accepted_residuals = _fit(accepted_returns, factor_turnover)
    raw_corr = _correlation(candidate_returns, accepted_returns)
    adjusted_corr = _correlation(candidate_residuals, accepted_residuals)
    candidate_factor_betas = (float(candidate_betas[1]), float(candidate_betas[2]),
                              float(candidate_betas[3]))
    accepted_factor_betas = (float(accepted_betas[1]), float(accepted_betas[2]),
                             float(accepted_betas[3]))
    beta_distances = (abs(candidate_factor_betas[0] - accepted_factor_betas[0]),
                      abs(candidate_factor_betas[1] - accepted_factor_betas[1]),
                      abs(candidate_factor_betas[2] - accepted_factor_betas[2]))
    common_market_sector = all(distance <= factor_exposure_tolerance for distance in beta_distances[:2])
    alpha_duplicate = adjusted_corr >= correlation_threshold
    shared_factor = raw_corr >= correlation_threshold and common_market_sector
    reasons = tuple(name for name, enabled in (
        ("HIGH_TURNOVER_ADJUSTED_RESIDUAL_CORRELATION", alpha_duplicate),
        ("HIGH_RAW_CORRELATION_WITH_COMMON_MARKET_SECTOR_EXPOSURE", shared_factor),
    ) if enabled)
    evidence = {
        "candidate_run_sha256": candidate_run_sha256,
        "accepted_run_sha256": accepted_run_sha256,
        "factor_manifest_sha256": factor_manifest_sha256,
        "cost_model_sha256": cost_model_sha256,
        "decision_cutoff": decision_cutoff.isoformat(),
        "rows": [{"candidate": {"decision_at": c.decision_at.isoformat(),
                                 "outcome_available_at": c.outcome_available_at.isoformat(),
                                 "net_return": c.net_return, "turnover": c.turnover},
                  "accepted": {"net_return": a.net_return, "turnover": a.turnover},
                  "market_return": c.market_return, "sector_return": c.sector_return}
                 for c, a in zip(candidate, accepted, strict=True)],
    }
    evidence_hash = hashlib.sha256(json.dumps(evidence, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    report = PortfolioAlphaRedundancyReport(candidate_id, accepted_strategy_id, len(candidate),
        raw_corr, adjusted_corr, candidate_factor_betas,
        accepted_factor_betas, beta_distances,
        common_market_sector, alpha_duplicate, shared_factor, reasons,
        decision_cutoff, evidence_hash, "")
    report_hash = hashlib.sha256(json.dumps(report.body(), sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return PortfolioAlphaRedundancyReport(candidate_id, accepted_strategy_id, len(candidate),
        raw_corr, adjusted_corr, report.candidate_factor_betas, report.accepted_factor_betas,
        beta_distances, common_market_sector, alpha_duplicate, shared_factor, reasons,
        decision_cutoff, evidence_hash, report_hash)


__all__ = ["PortfolioAlphaRedundancyReport", "PortfolioRedundancyError",
           "StrategyReturnPoint", "compare_portfolio_alpha_redundancy"]
