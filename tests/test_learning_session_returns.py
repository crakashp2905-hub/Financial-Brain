from decimal import Decimal

import pytest

from financial_brain.learning.session_returns import (
    SessionActivity,
    SessionReturnError,
    SessionReturnObservation,
    build_session_return_series,
)


def row(session, activity, value):
    return SessionReturnObservation(session, activity, value, "a" * 64)


def test_cash_days_are_explicit_zero_returns_and_included_in_sharpe():
    sessions = ("s1", "s2", "s3")
    rows = (
        row("s1", SessionActivity.TRADED, Decimal("0.02")),
        row("s2", SessionActivity.CASH_NO_TRADE, Decimal("0")),
        row("s3", SessionActivity.TRADED, Decimal("-0.01")),
    )
    result = build_session_return_series(expected_sessions=sessions, observations=rows)
    assert result.session_returns == (Decimal("0.02"), Decimal(0), Decimal("-0.01"))
    assert result.compounded_net_return == Decimal("0.0098")
    assert result.annualized_sharpe is not None
    assert len(result.record_sha256) == 64


def test_cash_day_changes_sharpe_and_does_not_disappear_from_denominator():
    traded = (row("s1", SessionActivity.TRADED, Decimal("0.01")),
              row("s2", SessionActivity.TRADED, Decimal("0.01")))
    with_cash = (traded[0], row("s2", SessionActivity.CASH_NO_TRADE, Decimal(0)))
    sharp_traded = build_session_return_series(expected_sessions=("s1", "s2"),
                                               observations=traded).annualized_sharpe
    sharp_cash = build_session_return_series(expected_sessions=("s1", "s2"),
                                             observations=with_cash).annualized_sharpe
    assert sharp_traded is None  # zero variance is undefined, not infinite skill
    assert sharp_cash is not None


@pytest.mark.parametrize("expected, rows, message", [
    (("s1", "s2"), (row("s1", SessionActivity.TRADED, Decimal("0.01")),), "every expected session"),
    (("s1", "s2"), (row("s2", SessionActivity.TRADED, Decimal("0.01")),
                     row("s1", SessionActivity.TRADED, Decimal("0.01"))), "in order"),
])
def test_missing_or_unavailable_sessions_are_not_silently_filled_as_cash(expected, rows, message):
    with pytest.raises(SessionReturnError, match=message):
        build_session_return_series(expected_sessions=expected, observations=rows)


def test_unavailable_session_cannot_be_constructed_as_cash():
    with pytest.raises(SessionReturnError, match="unavailable session"):
        row("s1", SessionActivity.UNAVAILABLE, None)


def test_traded_and_cash_rows_need_reconciled_return_and_zero_cash_return():
    with pytest.raises(SessionReturnError, match="reconciled net return"):
        row("s1", SessionActivity.TRADED, None)
    with pytest.raises(SessionReturnError, match="explicit zero"):
        row("s1", SessionActivity.CASH_NO_TRADE, Decimal("0.001"))


def test_sessions_and_evidence_must_be_valid():
    with pytest.raises(SessionReturnError, match="unique"):
        build_session_return_series(expected_sessions=("s1", "s1"), observations=())
    with pytest.raises(SessionReturnError, match="evidence SHA-256"):
        SessionReturnObservation("s1", SessionActivity.CASH_NO_TRADE, Decimal(0), "bad")
