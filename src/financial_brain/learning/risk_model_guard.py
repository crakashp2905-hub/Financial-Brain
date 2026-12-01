"""Fail-closed aggregation of risk-model health, coverage, correlation and budget checks."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass


class RiskModelGuardError(ValueError):
    """Malformed risk-model evidence; absence is a block, never a pass."""


@dataclass(frozen=True, slots=True)
class RiskModelEvidence:
    covariance_available: bool
    expected_observations: int
    observed_observations: int
    minimum_observations: int
    maximum_observed_correlation: float | None
    maximum_allowed_correlation: float
    estimated_tail_loss_fraction: float | None
    estimated_tail_loss_uncertainty_fraction: float | None
    risk_budget_fraction: float
    model_errors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RiskModelGuardDecision:
    permitted_for_research_paper: bool
    reasons: tuple[str, ...]
    observation_coverage: float
    correlation_excess: float | None
    risk_budget_excess: float | None
    evidence_sha256: str
    live_execution_allowed: bool = False


def evaluate_risk_model_guard(evidence: RiskModelEvidence) -> RiskModelGuardDecision:
    """Aggregate independent risk-model evidence; any unknown/failure blocks paper eligibility."""
    if not isinstance(evidence, RiskModelEvidence):
        raise RiskModelGuardError("typed risk-model evidence is required")
    if type(evidence.covariance_available) is not bool:
        raise RiskModelGuardError("covariance availability must be explicit boolean evidence")
    counts = (evidence.expected_observations, evidence.observed_observations,
              evidence.minimum_observations)
    if any(type(value) is not int or value < 0 for value in counts) or evidence.expected_observations == 0:
        raise RiskModelGuardError("observation counts must be valid and expected count positive")
    numeric = (evidence.maximum_allowed_correlation, evidence.risk_budget_fraction)
    optional = (evidence.maximum_observed_correlation, evidence.estimated_tail_loss_fraction,
                evidence.estimated_tail_loss_uncertainty_fraction)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
           for value in numeric) or any(value is not None and (
               isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value))
           for value in optional):
        raise RiskModelGuardError("correlation and budget inputs must be finite or explicitly unavailable")
    if (not 0 <= evidence.maximum_allowed_correlation <= 1
            or not 0 < evidence.risk_budget_fraction <= 1
            or (evidence.maximum_observed_correlation is not None
                and not -1 <= evidence.maximum_observed_correlation <= 1)
            or (evidence.estimated_tail_loss_fraction is not None
                and not 0 <= evidence.estimated_tail_loss_fraction <= 1)
            or (evidence.estimated_tail_loss_uncertainty_fraction is not None
                and not 0 <= evidence.estimated_tail_loss_uncertainty_fraction <= 1)
            or evidence.observed_observations > evidence.expected_observations
            or not isinstance(evidence.model_errors, tuple)
            or any(not isinstance(error, str) or not error.strip() for error in evidence.model_errors)):
        raise RiskModelGuardError("risk evidence violates configured bounds")

    reasons: list[str] = []
    coverage = evidence.observed_observations / evidence.expected_observations
    correlation_excess: float | None = None
    budget_excess: float | None = None
    if not evidence.covariance_available:
        reasons.append("COVARIANCE_MODEL_UNAVAILABLE")
    if evidence.observed_observations < evidence.expected_observations:
        reasons.append("RISK_OBSERVATIONS_MISSING")
    if evidence.observed_observations < evidence.minimum_observations:
        reasons.append("RISK_OBSERVATION_FLOOR_NOT_MET")
    if evidence.maximum_observed_correlation is None:
        reasons.append("CORRELATION_ESTIMATE_MISSING")
    else:
        correlation_excess = max(0.0, evidence.maximum_observed_correlation - evidence.maximum_allowed_correlation)
        if correlation_excess > 0:
            reasons.append("UNEXPECTED_POSITION_CORRELATION")
    if evidence.estimated_tail_loss_fraction is None:
        reasons.append("TAIL_LOSS_ESTIMATE_MISSING")
    if evidence.estimated_tail_loss_uncertainty_fraction is None:
        reasons.append("TAIL_LOSS_UNCERTAINTY_MISSING")
    else:
        if evidence.estimated_tail_loss_fraction is None:
            budget_excess = None
        else:
            budget_excess = max(0.0, evidence.estimated_tail_loss_fraction
                                + evidence.estimated_tail_loss_uncertainty_fraction
                                - evidence.risk_budget_fraction)
        if budget_excess is not None and budget_excess > 0:
            reasons.append("TAIL_RISK_BUDGET_BREACHED")
    reasons.extend(f"RISK_MODEL_ERROR:{error}" for error in evidence.model_errors)
    body = {"schema": "fb.learning.risk_model_guard.v1",
            "evidence": {name: getattr(evidence, name) for name in evidence.__dataclass_fields__},
            "coverage": coverage, "correlation_excess": correlation_excess,
            "risk_budget_excess": budget_excess, "reasons": reasons,
            "permitted_for_research_paper": not reasons, "live_execution_allowed": False}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return RiskModelGuardDecision(not reasons, tuple(reasons), coverage,
                                  correlation_excess, budget_excess, digest)


__all__ = ["RiskModelEvidence", "RiskModelGuardDecision", "RiskModelGuardError",
           "evaluate_risk_model_guard"]
