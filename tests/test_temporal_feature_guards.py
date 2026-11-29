from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from financial_brain.features.temporal_guards import (
    TemporalFeatureError,
    TemporalFeatureUse,
    validate_temporal_feature,
)


DECISION = datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc)
TODAY = date(2026, 11, 30)


def use(**changes):
    base = TemporalFeatureUse(
        feature_id="rsi-14", observed_at=DECISION - timedelta(minutes=1),
        available_at=DECISION - timedelta(seconds=30), source_session=TODAY,
        decision_session=TODAY, decision_at=DECISION, max_age_seconds=120,
    )
    return replace(base, **changes)


def test_accepts_fresh_available_same_session_feature_and_emits_evidence():
    evidence = validate_temporal_feature(use())
    assert evidence["status"] == "VALID"
    assert evidence["feature_id"] == "rsi-14"
    assert evidence["age_seconds"] == 60
    assert evidence["session_policy"] == "SAME_SESSION"


@pytest.mark.parametrize("changes", [
    {"observed_at": DECISION + timedelta(seconds=1)},
    {"available_at": DECISION + timedelta(seconds=1)},
    {"available_at": DECISION - timedelta(minutes=2)},
    {"observed_at": DECISION - timedelta(minutes=3)},
    {"source_session": date(2026, 12, 1)},
    {"source_session": date(2026, 11, 27)},
])
def test_rejects_future_unavailable_stale_or_cross_session_inputs(changes):
    with pytest.raises(TemporalFeatureError):
        validate_temporal_feature(use(**changes))


def test_completed_session_requires_closed_source_and_decision_available_value():
    close = datetime(2026, 11, 27, 10, 0, tzinfo=timezone.utc)
    source = date(2026, 11, 27)
    valid = use(
        source_session=source,
        session_policy="COMPLETED_SESSION",
        source_session_close_at=close,
        observed_at=close,
        available_at=close + timedelta(seconds=1),
        max_age_seconds=4 * 24 * 60 * 60,
    )
    assert validate_temporal_feature(valid)["session_policy"] == "COMPLETED_SESSION"
    for changes in (
        {"source_session_close_at": None},
        {"source_session_close_at": DECISION + timedelta(minutes=1)},
        {"observed_at": close - timedelta(seconds=1)},
        {"source_session_close_at": datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc)},
    ):
        with pytest.raises(TemporalFeatureError):
            validate_temporal_feature(replace(valid, **changes))


def test_rejects_expired_or_unbounded_forward_filled_contracts():
    expired = use(contract_expiry_at=DECISION)
    with pytest.raises(TemporalFeatureError, match="expired"):
        validate_temporal_feature(expired)
    with pytest.raises(TemporalFeatureError, match="explicit expiry"):
        validate_temporal_feature(use(was_forward_filled=True))
    accepted = use(
        was_forward_filled=True,
        contract_expiry_at=DECISION + timedelta(days=1),
    )
    assert validate_temporal_feature(accepted)["was_forward_filled"] is True


@pytest.mark.parametrize("changes", [
    {"decision_at": datetime(2026, 11, 30, 4, 0)},
    {"max_age_seconds": float("nan")},
    {"max_age_seconds": -1},
    {"max_age_seconds": True},
    {"session_policy": "UNRESTRICTED"},
    {"feature_id": " "},
])
def test_rejects_malformed_temporal_contract(changes):
    with pytest.raises(TemporalFeatureError):
        validate_temporal_feature(use(**changes))
