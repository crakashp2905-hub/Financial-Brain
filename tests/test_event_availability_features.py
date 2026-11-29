from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.features.event_availability import (
    EventAvailabilityError,
    SourceEvent,
    build_event_availability,
)


AS_OF = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)
SHA = "a" * 64


def event(event_id, kind, *, days_ago=1, published_at=None, available_at=None, revision_of=None):
    published = published_at or AS_OF - timedelta(days=days_ago)
    available = available_at or published + timedelta(seconds=1)
    return SourceEvent(event_id, "INE000000001", kind, published, available,
                       "NSE_FIXTURE", SHA, revision_of)


def test_counts_events_by_source_with_availability_clock_and_revision_lineage():
    records = [
        event("announcement-1", "NSE_FILING"),
        event("announcement-2", "BSE_ANNOUNCEMENT", days_ago=10),
        event("result-1", "RESULTS", days_ago=2),
        event("shareholding-1", "SHAREHOLDING", days_ago=40),
        event("result-revision", "FINANCIAL_REVISION", days_ago=3, revision_of="result-1"),
    ]
    result = build_event_availability(records, decision_at=AS_OF, windows_days=(5, 20, 60))
    sources = result["sources"]
    assert result["schema"] == "fb.event-availability.v1"
    assert sources["NSE_FILING"]["windows"]["5d"]["count"] == 1
    assert sources["BSE_ANNOUNCEMENT"]["windows"]["5d"]["count"] == 0
    assert sources["BSE_ANNOUNCEMENT"]["windows"]["20d"]["present"] is True
    assert sources["RESULTS"]["known_count"] == 1
    assert sources["SHAREHOLDING"]["windows"]["20d"]["count"] == 0
    assert sources["SHAREHOLDING"]["windows"]["60d"]["count"] == 1
    assert sources["FINANCIAL_REVISION"]["windows"]["5d"]["revision_count"] == 1
    assert sources["FINANCIAL_REVISION"]["lineage"] == [("NSE_FIXTURE", SHA)]


def test_future_or_not_yet_available_events_do_not_leak_into_decision_features():
    early_published_late_available = event(
        "late-receipt", "RESULTS", published_at=AS_OF - timedelta(minutes=1),
        available_at=AS_OF + timedelta(seconds=1))
    future_publication = event("future", "NSE_FILING", published_at=AS_OF + timedelta(minutes=1),
                               available_at=AS_OF + timedelta(minutes=1, seconds=1))
    result = build_event_availability([early_published_late_available, future_publication],
                                      decision_at=AS_OF)
    assert result["sources"]["RESULTS"]["known_count"] == 0
    assert result["sources"]["NSE_FILING"]["known_count"] == 0


def test_event_contract_rejects_bad_clocks_hashes_revision_and_duplicate_ids():
    with pytest.raises(EventAvailabilityError, match="timezone-aware"):
        event("naive", "RESULTS", published_at=datetime(2026, 11, 29))
    with pytest.raises(EventAvailabilityError, match="before publication"):
        event("wrong-order", "RESULTS", published_at=AS_OF, available_at=AS_OF - timedelta(seconds=1))
    with pytest.raises(EventAvailabilityError, match="SHA-256"):
        replace(event("bad-hash", "RESULTS"), source_sha256="invalid")
    with pytest.raises(EventAvailabilityError, match="different prior"):
        event("self-revision", "FINANCIAL_REVISION", revision_of="self-revision")
    duplicate = event("same-id", "RESULTS")
    with pytest.raises(EventAvailabilityError, match="unique"):
        build_event_availability([duplicate, duplicate], decision_at=AS_OF)


def test_windows_are_explicit_and_must_be_distinct_positive_calendar_days():
    with pytest.raises(EventAvailabilityError, match="distinct positive"):
        build_event_availability([], decision_at=AS_OF, windows_days=(0, 20))
    with pytest.raises(EventAvailabilityError, match="distinct positive"):
        build_event_availability([], decision_at=AS_OF, windows_days=(5, 5))

