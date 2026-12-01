"""Preregistered risk acceptance for prospective economic evaluation cohorts."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date, datetime, timezone


class RiskAcceptanceError(ValueError):
    """Invalid, late, or incomplete risk acceptance evidence."""


@dataclass(frozen=True, slots=True)
class RiskAcceptancePlan:
    plan_id: str
    preregistered_at_utc: datetime
    first_eligible_session: date
    max_drawdown_fraction: float
    max_worst_scenario_loss_inr: float
    max_operational_errors: int
    max_quote_age_ms: int
    max_concentration_fraction: float
    max_gross_exposure_fraction: float
    max_absolute_net_exposure_fraction: float

    def __post_init__(self) -> None:
        if not isinstance(self.plan_id, str) or not self.plan_id.strip():
            raise RiskAcceptanceError("plan ID is required")
        if (self.preregistered_at_utc.tzinfo is None
                or self.preregistered_at_utc.utcoffset() is None):
            raise RiskAcceptanceError("preregistration timestamp must be timezone-aware")
        if type(self.first_eligible_session) is not date:
            raise RiskAcceptanceError("first eligible session must be a calendar date")
        if self.preregistered_at_utc.astimezone(timezone.utc).date() >= self.first_eligible_session:
            raise RiskAcceptanceError("risk limits must be frozen before the first eligible session")
        bounded_fractions = (
            ("drawdown", self.max_drawdown_fraction, 0.0, 1.0),
            ("concentration", self.max_concentration_fraction, 0.0, 1.0),
        )
        for name, value, lower, upper in bounded_fractions:
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not lower < value <= upper):
                raise RiskAcceptanceError(f"maximum {name} fraction must be in (0, 1]")
        nonnegative = (
            ("scenario loss", self.max_worst_scenario_loss_inr),
            ("gross exposure", self.max_gross_exposure_fraction),
            ("absolute net exposure", self.max_absolute_net_exposure_fraction),
        )
        for name, value in nonnegative:
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value < 0):
                raise RiskAcceptanceError(f"maximum {name} must be finite and nonnegative")
        if (type(self.max_operational_errors) is not int or self.max_operational_errors < 0
                or type(self.max_quote_age_ms) is not int or self.max_quote_age_ms < 0):
            raise RiskAcceptanceError("operational-error and quote-age limits must be nonnegative integers")

    def body(self) -> dict[str, str | int | float]:
        return {
            "plan_id": self.plan_id,
            "preregistered_at_utc": self.preregistered_at_utc.astimezone(timezone.utc).isoformat(),
            "first_eligible_session": self.first_eligible_session.isoformat(),
            "max_drawdown_fraction": float(self.max_drawdown_fraction),
            "max_worst_scenario_loss_inr": float(self.max_worst_scenario_loss_inr),
            "max_operational_errors": self.max_operational_errors,
            "max_quote_age_ms": self.max_quote_age_ms,
            "max_concentration_fraction": float(self.max_concentration_fraction),
            "max_gross_exposure_fraction": float(self.max_gross_exposure_fraction),
            "max_absolute_net_exposure_fraction": float(self.max_absolute_net_exposure_fraction),
        }

    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class RiskObservation:
    session_date: date
    session_close_at_utc: datetime
    observed_at_utc: datetime
    peak_to_trough_drawdown_fraction: float
    worst_scenario_loss_inr: float
    operational_error_count: int
    max_quote_age_ms: int
    concentration_fraction: float
    gross_exposure_fraction: float
    absolute_net_exposure_fraction: float


def evaluate_risk_acceptance(plan: RiskAcceptancePlan, observation: RiskObservation) -> dict[str, object]:
    """Evaluate every preregistered risk limit; missing/invalid inputs cannot pass."""
    if not isinstance(plan, RiskAcceptancePlan) or not isinstance(observation, RiskObservation):
        raise RiskAcceptanceError("typed preregistered plan and risk observation are required")
    if type(observation.session_date) is not date:
        raise RiskAcceptanceError("risk observation session_date must be a calendar date")
    if (observation.session_close_at_utc.tzinfo is None
            or observation.session_close_at_utc.utcoffset() is None):
        raise RiskAcceptanceError("session close timestamp must be timezone-aware")
    if observation.observed_at_utc.tzinfo is None or observation.observed_at_utc.utcoffset() is None:
        raise RiskAcceptanceError("risk observation timestamp must be timezone-aware")
    if observation.session_date < plan.first_eligible_session:
        raise RiskAcceptanceError("risk observation predates the preregistered cohort")
    if (observation.observed_at_utc.astimezone(timezone.utc)
            < observation.session_close_at_utc.astimezone(timezone.utc)):
        raise RiskAcceptanceError("risk observation timestamp predates session close")
    if (type(observation.operational_error_count) is not int or observation.operational_error_count < 0
            or type(observation.max_quote_age_ms) is not int or observation.max_quote_age_ms < 0):
        raise RiskAcceptanceError("observed operational errors and quote age must be nonnegative integers")
    measured = {
        "peak_to_trough_drawdown_fraction": observation.peak_to_trough_drawdown_fraction,
        "worst_scenario_loss_inr": observation.worst_scenario_loss_inr,
        "concentration_fraction": observation.concentration_fraction,
        "gross_exposure_fraction": observation.gross_exposure_fraction,
        "absolute_net_exposure_fraction": observation.absolute_net_exposure_fraction,
    }
    for name, value in measured.items():
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value < 0):
            raise RiskAcceptanceError(f"observed {name} must be finite and nonnegative")
    if observation.peak_to_trough_drawdown_fraction > 1:
        raise RiskAcceptanceError("observed drawdown fraction cannot exceed one")
    checks = {
        "max_drawdown": observation.peak_to_trough_drawdown_fraction <= plan.max_drawdown_fraction,
        "worst_scenario_loss": observation.worst_scenario_loss_inr <= plan.max_worst_scenario_loss_inr,
        "operational_errors": observation.operational_error_count <= plan.max_operational_errors,
        "quote_age": observation.max_quote_age_ms <= plan.max_quote_age_ms,
        "concentration": observation.concentration_fraction <= plan.max_concentration_fraction,
        "gross_exposure": observation.gross_exposure_fraction <= plan.max_gross_exposure_fraction,
        "absolute_net_exposure": observation.absolute_net_exposure_fraction
                                 <= plan.max_absolute_net_exposure_fraction,
    }
    body: dict[str, object] = {
        "schema": "fb.forward_edge.risk_acceptance.v1",
        "plan_sha256": plan.sha256(),
        "session_date": observation.session_date.isoformat(),
        "session_close_at_utc": observation.session_close_at_utc.astimezone(timezone.utc).isoformat(),
        "observed_at_utc": observation.observed_at_utc.astimezone(timezone.utc).isoformat(),
        "checks": checks,
        "status": "PASS" if all(checks.values()) else "FAIL",
        "limits": plan.body(),
        "observed": {
            **measured,
            "operational_error_count": observation.operational_error_count,
            "max_quote_age_ms": observation.max_quote_age_ms,
        },
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode("utf-8")).hexdigest()
    return {**body, "report_sha256": digest}
