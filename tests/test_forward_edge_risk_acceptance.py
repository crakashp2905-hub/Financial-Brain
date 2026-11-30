from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from financial_brain.forward_edge.risk_acceptance import (
    RiskAcceptanceError,
    RiskAcceptancePlan,
    RiskObservation,
    evaluate_risk_acceptance,
)


REGISTERED = datetime(2026, 11, 1, 12, tzinfo=timezone.utc)
FIRST_SESSION = date(2026, 11, 2)
OBSERVED_AT = datetime(2026, 11, 2, 10, tzinfo=timezone.utc)


def _plan(**changes) -> RiskAcceptancePlan:
    values = {
        "plan_id": "risk-cohort-1",
        "preregistered_at_utc": REGISTERED,
        "first_eligible_session": FIRST_SESSION,
        "max_drawdown_fraction": 0.15,
        "max_worst_scenario_loss_inr": 25_000.0,
        "max_operational_errors": 0,
        "max_quote_age_ms": 2_000,
        "max_concentration_fraction": 0.30,
        "max_gross_exposure_fraction": 1.25,
        "max_absolute_net_exposure_fraction": 0.60,
    }
    return RiskAcceptancePlan(**{**values, **changes})


def _observation(**changes) -> RiskObservation:
    values = {
        "session_date": FIRST_SESSION,
        "session_close_at_utc": datetime(2026, 11, 2, 9, 45, tzinfo=timezone.utc),
        "observed_at_utc": OBSERVED_AT,
        "peak_to_trough_drawdown_fraction": 0.10,
        "worst_scenario_loss_inr": 18_000.0,
        "operational_error_count": 0,
        "max_quote_age_ms": 1_200,
        "concentration_fraction": 0.20,
        "gross_exposure_fraction": 1.05,
        "absolute_net_exposure_fraction": 0.35,
    }
    return RiskObservation(**{**values, **changes})


def test_preregistered_risk_plan_hashes_every_limit_and_valid_observation_passes():
    plan = _plan()
    report = evaluate_risk_acceptance(plan, _observation())
    assert report["status"] == "PASS"
    assert all(report["checks"].values())
    assert report["limits"]["max_operational_errors"] == 0
    assert report["limits"]["max_quote_age_ms"] == 2_000
    assert report["plan_sha256"] == plan.sha256()
    assert len(report["report_sha256"]) == 64

    changed = _plan(max_quote_age_ms=1_500)
    assert changed.sha256() != plan.sha256()


@pytest.mark.parametrize(("field", "value", "check"), [
    ("peak_to_trough_drawdown_fraction", 0.16, "max_drawdown"),
    ("worst_scenario_loss_inr", 25_001.0, "worst_scenario_loss"),
    ("operational_error_count", 1, "operational_errors"),
    ("max_quote_age_ms", 2_001, "quote_age"),
    ("concentration_fraction", 0.31, "concentration"),
    ("gross_exposure_fraction", 1.26, "gross_exposure"),
    ("absolute_net_exposure_fraction", 0.61, "absolute_net_exposure"),
])
def test_each_locked_risk_limit_independently_fails(field, value, check):
    report = evaluate_risk_acceptance(_plan(), _observation(**{field: value}))
    assert report["status"] == "FAIL"
    assert report["checks"][check] is False


def test_plan_must_predate_first_session_and_observation_must_follow_plan():
    with pytest.raises(RiskAcceptanceError, match="frozen before"):
        _plan(preregistered_at_utc=datetime(2026, 11, 2, 9, tzinfo=timezone.utc))
    with pytest.raises(RiskAcceptanceError, match="predates the preregistered cohort"):
        evaluate_risk_acceptance(
            _plan(), _observation(session_date=date(2026, 11, 1)),
        )
    with pytest.raises(RiskAcceptanceError, match="timestamp predates session close"):
        evaluate_risk_acceptance(
            _plan(), _observation(observed_at_utc=datetime(2026, 11, 2, 9, 44, tzinfo=timezone.utc)),
        )


def test_invalid_numeric_limits_and_missing_timestamps_fail_closed():
    with pytest.raises(RiskAcceptanceError, match="maximum drawdown"):
        _plan(max_drawdown_fraction=float("nan"))
    with pytest.raises(RiskAcceptanceError, match="scenario loss"):
        _plan(max_worst_scenario_loss_inr=-1.0)
    with pytest.raises(RiskAcceptanceError, match="timezone-aware"):
        _plan(preregistered_at_utc=datetime(2026, 11, 1, 12))
    with pytest.raises(RiskAcceptanceError, match="finite and nonnegative"):
        evaluate_risk_acceptance(_plan(), _observation(gross_exposure_fraction=float("nan")))
