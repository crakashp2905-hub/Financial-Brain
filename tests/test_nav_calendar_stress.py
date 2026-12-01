from datetime import date, datetime, time, timezone

import pytest

from financial_brain.forward_edge.nav_calendar_stress import (
    NavCalendarStressError,
    NavDelayScenario,
    evaluate_nav_calendar_stress,
)
from financial_brain.forward_edge.venue_calendar import Session, VenueCalendar
from financial_brain.kernel.trading_clock import (
    BusinessCalendar, CalendarDomain, NavPublication,
)


UTC = timezone.utc
RECORDED = datetime(2026, 11, 20, 12, tzinfo=UTC)


def _inputs(*, market_days=(23, 25, 26, 27)):
    day = lambda n: date(2026, 11, n)
    scheme = BusinessCalendar(
        calendar_id="scheme-1", domain=CalendarDomain.SCHEME,
        coverage_start=day(23), source_as_of=day(27),
        open_days=frozenset(day(n) for n in (23, 24, 25, 27)),
        source_ref="synthetic-scheme-calendar", source_sha256="a" * 64,
        recorded_at=RECORDED,
    )
    venue = VenueCalendar((
        Session(
            venue="NSE", day=day(n), opens=time(9, 15), closes=time(15, 30),
            session_type="REGULAR", source_ref="synthetic-exchange-calendar",
            source_sha256="b" * 64, recorded_at=RECORDED,
        ) for n in market_days
    ), source_as_of=day(27))
    publications = (NavPublication(
        scheme_id="scheme-1", business_date=day(23),
        published_at=datetime(2026, 11, 23, 13, tzinfo=UTC),
        source_ref="synthetic-nav-publication", source_sha256="c" * 64,
    ),)
    return scheme, venue, publications


def _evaluate(scenarios=None, *, market_days=(23, 25, 26, 27)):
    scheme, venue, publications = _inputs(market_days=market_days)
    return evaluate_nav_calendar_stress(
        scheme_id="scheme-1", venue="NSE", scheme_calendar=scheme,
        exchange_calendar=venue, exchange_coverage_start=date(2026, 11, 23),
        publications=publications,
        scenarios=scenarios or (NavDelayScenario("observed", 0),
                                NavDelayScenario("two-day-delay", 172800)),
    )


def test_nav_delay_and_cross_calendar_holidays_are_reported_together():
    report = _evaluate()
    immediate, delayed = report["observations"]
    assert immediate["first_market_session_close_with_nav_visible"] == "2026-11-25"
    assert delayed["first_market_session_close_with_nav_visible"] == "2026-11-26"
    assert immediate["scheme_only_days_through_visibility"] == ["2026-11-24"]
    assert immediate["market_only_days_through_visibility"] == []
    assert delayed["market_only_days_through_visibility"] == ["2026-11-26"]
    assert report["interpretation"] == "SENSITIVITY_ONLY_NOT_PREDICTIVE_OR_EXECUTION_EVIDENCE"
    assert len(report["report_sha256"]) == 64


def test_no_market_session_after_stress_horizon_fails_closed():
    with pytest.raises(NavCalendarStressError, match="no session close"):
        _evaluate((NavDelayScenario("beyond-horizon", 10 * 86400),))


def test_invalid_delay_and_uncovered_exchange_start_fail_closed():
    with pytest.raises(NavCalendarStressError, match="non-negative integer"):
        _evaluate((NavDelayScenario("negative", -1),))
    scheme, venue, publications = _inputs()
    with pytest.raises(NavCalendarStressError, match="starts after"):
        evaluate_nav_calendar_stress(
            scheme_id="scheme-1", venue="NSE", scheme_calendar=scheme,
            exchange_calendar=venue, exchange_coverage_start=date(2026, 11, 24),
            publications=publications, scenarios=(NavDelayScenario("base", 0),),
        )


def test_malformed_or_unrepresentable_delay_inputs_fail_closed():
    with pytest.raises(NavCalendarStressError, match="need an ID"):
        _evaluate((NavDelayScenario(None, 0),))
    with pytest.raises(NavCalendarStressError, match="datetime range"):
        _evaluate((NavDelayScenario("unrepresentable", 10**30),))
