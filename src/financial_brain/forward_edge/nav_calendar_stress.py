"""Stress observed NAV publication delays against sourced fund and venue calendars.

This is a calendar sensitivity tool. It does not infer NAV values, exchange
holidays, fills, or tradable alpha. Delay offsets are explicit synthetic cases.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from financial_brain.forward_edge.venue_calendar import CalendarError, VenueCalendar
from financial_brain.kernel.trading_clock import (
    BusinessCalendar, CalendarDomain, NavPublication, TradingClockError,
)


class NavCalendarStressError(ValueError):
    """NAV timing or either sourced calendar cannot support the requested stress."""


@dataclass(frozen=True, slots=True)
class NavDelayScenario:
    scenario_id: str
    additional_delay_seconds: int


def evaluate_nav_calendar_stress(
    *,
    scheme_id: str,
    venue: str,
    scheme_calendar: BusinessCalendar,
    exchange_calendar: VenueCalendar,
    exchange_coverage_start: date,
    publications: tuple[NavPublication, ...],
    scenarios: tuple[NavDelayScenario, ...],
) -> dict[str, Any]:
    """Report when a NAV would first be visible by a market-session close.

    For each sourced NAV publication and explicit delay offset, the first venue
    session whose close is at or after the delayed timestamp is found. Every
    calendar date from NAV business date through that session is checked against
    both calendars and mismatches are reported. Caller-provided coverage start
    is mandatory because ``VenueCalendar`` stores a sourced end horizon only.
    """
    if not isinstance(scheme_id, str) or not scheme_id.strip() or not isinstance(venue, str) or not venue.strip():
        raise NavCalendarStressError("scheme_id and venue are required")
    if scheme_calendar.calendar_id != scheme_id or scheme_calendar.domain is not CalendarDomain.SCHEME:
        raise NavCalendarStressError("scheme calendar identity or domain does not match scheme_id")
    if (not publications or not scenarios
            or any(not isinstance(row, NavPublication) for row in publications)
            or any(not isinstance(row, NavDelayScenario) for row in scenarios)):
        raise NavCalendarStressError("sourced NAV publications and delay scenarios are required")
    if len({(row.scheme_id, row.business_date) for row in publications}) != len(publications):
        raise NavCalendarStressError("NAV publications must have unique scheme and business dates")
    if len({row.scenario_id for row in scenarios}) != len(scenarios):
        raise NavCalendarStressError("delay scenario IDs must be unique")
    if any(not isinstance(row.scenario_id, str) or not row.scenario_id.strip()
           or type(row.additional_delay_seconds) is not int
           or row.additional_delay_seconds < 0 for row in scenarios):
        raise NavCalendarStressError("delay scenarios need an ID and non-negative integer seconds")
    if any(row.scheme_id != scheme_id for row in publications):
        raise NavCalendarStressError("every NAV publication must belong to scheme_id")

    if exchange_coverage_start > min(row.business_date for row in publications):
        raise NavCalendarStressError("exchange calendar coverage starts after a NAV business date")

    try:
        for publication in publications:
            if not scheme_calendar.is_open(publication.business_date):
                raise NavCalendarStressError("NAV business date is not open on the sourced scheme calendar")
        calendar_start = max(exchange_coverage_start, scheme_calendar.coverage_start)
        calendar_end = min(exchange_calendar.source_as_of, scheme_calendar.source_as_of)
        if calendar_start > calendar_end:
            raise NavCalendarStressError("sourced market and fund calendar horizons do not overlap")

        observations: list[dict[str, Any]] = []
        for publication in sorted(publications, key=lambda row: (row.business_date, row.published_at)):
            if publication.business_date < scheme_calendar.coverage_start:
                raise NavCalendarStressError("NAV business date precedes scheme-calendar coverage")
            for scenario in scenarios:
                try:
                    visible_at = publication.published_at + timedelta(
                        seconds=scenario.additional_delay_seconds,
                    )
                except OverflowError as exc:
                    raise NavCalendarStressError("delay scenario exceeds datetime range") from exc
                first_usable: tuple[date, str] | None = None
                first_day = max(publication.business_date, exchange_coverage_start)
                for day in (first_day + timedelta(days=offset)
                            for offset in range((exchange_calendar.source_as_of - first_day).days + 1)):
                    if exchange_calendar.is_session(venue, day):
                        _, close_utc = exchange_calendar.session_bounds_utc(venue, day)
                        if visible_at <= close_utc:
                            first_usable = day, close_utc.isoformat()
                            break
                if first_usable is None:
                    raise NavCalendarStressError(
                        f"venue calendar has no session close after NAV visibility for {scenario.scenario_id}"
                    )
                usable_day, usable_close = first_usable
                market_only: list[str] = []
                scheme_only: list[str] = []
                both_open: list[str] = []
                for offset in range((usable_day - publication.business_date).days + 1):
                    day = publication.business_date + timedelta(days=offset)
                    try:
                        fund_open = scheme_calendar.is_open(day)
                        market_open = exchange_calendar.is_session(venue, day)
                    except (CalendarError, TradingClockError) as exc:
                        raise NavCalendarStressError(f"calendar coverage gap on {day}: {exc}") from exc
                    if market_open and fund_open:
                        both_open.append(day.isoformat())
                    elif market_open:
                        market_only.append(day.isoformat())
                    elif fund_open:
                        scheme_only.append(day.isoformat())
                observations.append({
                    "scheme_id": scheme_id,
                    "venue": venue,
                    "nav_business_date": publication.business_date.isoformat(),
                    "publication_source_ref": publication.source_ref,
                    "publication_source_sha256": publication.source_sha256,
                    "published_at": publication.published_at.isoformat(),
                    "scenario_id": scenario.scenario_id,
                    "additional_delay_seconds": scenario.additional_delay_seconds,
                    "stressed_visible_at": visible_at.isoformat(),
                    "first_market_session_close_with_nav_visible": usable_day.isoformat(),
                    "first_market_session_close_utc": usable_close,
                    "market_only_days_through_visibility": market_only,
                    "scheme_only_days_through_visibility": scheme_only,
                    "both_open_days_through_visibility": both_open,
                    "calendar_mismatch_day_count": len(market_only) + len(scheme_only),
                })
    except CalendarError as exc:
        raise NavCalendarStressError(str(exc)) from exc

    body: dict[str, Any] = {
        "schema": "fb.nav-calendar-delay-stress.v1",
        "scheme_id": scheme_id,
        "venue": venue,
        "scheme_calendar_sha256": scheme_calendar.sha256(),
        "exchange_calendar_sha256": exchange_calendar.sha256(),
        "exchange_coverage_start": exchange_coverage_start.isoformat(),
        "scenario_count": len(scenarios),
        "publication_count": len(publications),
        "observations": observations,
        "interpretation": "SENSITIVITY_ONLY_NOT_PREDICTIVE_OR_EXECUTION_EVIDENCE",
        "limitations": [
            "DELAY_OFFSETS_ARE_SYNTHETIC_SCENARIOS",
            "NAV_PUBLICATION_FACTS_AND_CALENDAR_SOURCES_MUST_BE_AUTHENTICATED_BY_CALLER",
            "FIRST_SESSION_CLOSE_IS_A_VISIBILITY_MEASURE_NOT_AN_EXECUTION_FILL",
            "NO_NAV_VALUE_OR_INVESTMENT_RETURN_IS_INFERRED",
        ],
    }
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    return body


__all__ = ["NavCalendarStressError", "NavDelayScenario", "evaluate_nav_calendar_stress"]
