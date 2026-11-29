from datetime import date, datetime, timedelta, timezone
from dataclasses import replace

import pytest

from financial_brain.features.stability import (
    FeatureObservation,
    FeatureStabilityError,
    FeatureStabilityPolicy,
    evaluate_feature_stability,
)


AS_OF = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


def observation(day: int, value: float | None, *, feature="ret", instrument="NSE:ABC",
                regime="TREND", provider="KITE", available_at=None):
    session = date(2026, 11, day)
    return FeatureObservation(
        feature, instrument, regime, provider, session,
        available_at or datetime(2026, 11, day, 11, tzinfo=timezone.utc), value,
    )


def policy(**changes):
    base = FeatureStabilityPolicy(
        date(2026, 11, 1), date(2026, 11, 10),
        date(2026, 11, 11), date(2026, 11, 20), AS_OF,
        min_observations=5, psi_threshold=0.2, mean_shift_threshold=1.0,
        missingness_delta_threshold=0.2, quantile_bins=5,
    )
    return replace(base, **changes)


def sample(*, shift=0.0, provider="KITE", missing_current=False):
    rows = []
    for i in range(10):
        rows.append(observation(i + 1, i / 100, provider=provider))
        value = None if missing_current else i / 100 + shift
        rows.append(observation(i + 11, value, provider=provider))
    return rows


def test_stable_feature_reports_zero_drift_under_prespecified_windows():
    report = evaluate_feature_stability(sample(), policy())
    assert report["schema"] == "fb.feature-stability-report.v1"
    assert report["automatic_retraining"] is False
    assert report["summary"] == {"group_count": 1, "alert_count": 0,
                                 "insufficient_count": 0, "stable_count": 1}
    assert report["groups"][0]["status"] == "STABLE"


def test_mean_and_distribution_shifts_raise_actionable_alert_reasons():
    group = evaluate_feature_stability(sample(shift=5.0), policy())["groups"][0]
    assert group["status"] == "ALERT"
    assert "PSI_THRESHOLD_EXCEEDED" in group["alert_reasons"]
    assert "STANDARDIZED_MEAN_SHIFT_THRESHOLD_EXCEEDED" in group["alert_reasons"]


def test_missingness_and_provider_are_reported_separately():
    rows = sample(missing_current=True) + sample(provider="NSE")
    report = evaluate_feature_stability(rows, policy())
    by_provider = {group["provider"]: group for group in report["groups"]}
    assert set(by_provider) == {"KITE", "NSE"}
    assert by_provider["KITE"]["status"] == "ALERT"
    assert by_provider["KITE"]["current_missing_count"] == 10
    assert "MISSINGNESS_DELTA_THRESHOLD_EXCEEDED" in by_provider["KITE"]["alert_reasons"]
    assert by_provider["NSE"]["status"] == "STABLE"


def test_future_available_extreme_observation_is_excluded_at_as_of():
    rows = sample()
    rows.append(observation(
        20, 100000.0,
        available_at=AS_OF + timedelta(seconds=1),
    ))
    report = evaluate_feature_stability(rows, policy())
    assert report["groups"][0]["status"] == "STABLE"
    assert report["groups"][0]["current_count"] == 10


def test_small_cohorts_are_labeled_insufficient_not_stable():
    report = evaluate_feature_stability(sample()[:6], policy(min_observations=5))
    assert report["groups"][0]["status"] == "INSUFFICIENT_DATA"
    assert report["summary"]["insufficient_count"] == 1


def test_policy_requires_separated_windows_and_finite_nonnegative_thresholds():
    with pytest.raises(FeatureStabilityError, match="non-overlapping"):
        FeatureStabilityPolicy(
            date(2026, 11, 1), date(2026, 11, 12), date(2026, 11, 11),
            date(2026, 11, 20), AS_OF,
        )
    with pytest.raises(FeatureStabilityError, match="thresholds"):
        policy(psi_threshold=float("nan"))


def test_observations_reject_naive_clocks_nonfinite_values_and_bad_identity():
    with pytest.raises(FeatureStabilityError, match="timezone-aware"):
        observation(1, 1.0, available_at=datetime(2026, 11, 1, 11))
    with pytest.raises(FeatureStabilityError, match="finite numeric"):
        observation(1, float("inf"))
    with pytest.raises(FeatureStabilityError, match="IDs are required"):
        FeatureObservation("", "NSE:ABC", "TREND", "KITE", date(2026, 11, 1), AS_OF, 1.0)
