from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.forward_edge.adverse_selection import (
    AdverseSelectionError,
    ObservedFill,
    estimate_adverse_selection,
)
from financial_brain.forward_edge.market_events import EventKind, MarketEvent
from financial_brain.forward_edge.quote_archive import QuoteArchive


T0 = datetime(2026, 11, 25, 5, 0, tzinfo=timezone.utc)


def _fill(index, side="BUY"):
    at = T0 + timedelta(seconds=index * 10)
    return ObservedFill(f"fill-{index}", "NSE:ABC", side, 1, 100, at,
                        "kite:paper-fill", f"receipt-{index}")


def _quote(fill, index, *, offset=0.0, source="kite:observed", seconds=1):
    at = fill.filled_at + timedelta(seconds=seconds)
    return MarketEvent(event_id=f"q-{index}-{seconds}", kind=EventKind.QUOTE, venue="NSE",
                       instrument_id="NSE:ABC", event_time=at, received_at=at,
                       available_at=at, payload={"bid": 99.9 + offset, "ask": 100.1 + offset},
                       source=source, evidence_id="quote-evidence")


def test_observed_markout_reports_empirical_uncertainty_and_hashes_quote_events(tmp_path):
    archive = QuoteArchive(tmp_path / "quotes.sqlite3")
    try:
        fills = tuple(_fill(index) for index in range(20))
        for index, fill in enumerate(fills):
            archive.append(_quote(fill, index, offset=-.1))
        result = estimate_adverse_selection(
            archive=archive, fills=fills, instrument_id="NSE:ABC", session_date=T0.date(),
            horizons=(timedelta(seconds=1),), as_of=T0 + timedelta(minutes=10),
            max_quote_age=timedelta(seconds=2), minimum_observations=20)
        report, = result["reports"]
        assert report["estimate_available"] is True
        assert report["observations"] == 20
        assert report["median_adverse_selection_bps"] == pytest.approx(10)
        assert report["empirical_p10_p90_bps"] == pytest.approx([10, 10])
        assert report["calibrated"] is True
        assert len(report["quote_event_hashes"]) == 20
        assert result["limitations"]
    finally:
        archive.close()


def test_sparse_or_fixture_only_evidence_is_not_promoted_to_calibrated_estimate(tmp_path):
    archive = QuoteArchive(tmp_path / "quotes.sqlite3")
    try:
        fills = tuple(_fill(index, side="SELL") for index in range(3))
        for index, fill in enumerate(fills):
            archive.append(_quote(fill, index, offset=.1, source="kite-fixture"))
        result = estimate_adverse_selection(
            archive=archive, fills=fills, instrument_id="NSE:ABC", session_date=T0.date(),
            horizons=(timedelta(seconds=1),), as_of=T0 + timedelta(minutes=1),
            max_quote_age=timedelta(seconds=2), minimum_observations=3)
        report, = result["reports"]
        assert report["median_adverse_selection_bps"] == pytest.approx(10)
        assert report["calibrated"] is False
        insufficient = estimate_adverse_selection(
            archive=archive, fills=fills[:2], instrument_id="NSE:ABC", session_date=T0.date(),
            horizons=(timedelta(seconds=1),), as_of=T0 + timedelta(minutes=1),
            max_quote_age=timedelta(seconds=2), minimum_observations=3)
        assert insufficient["reports"][0]["estimate_available"] is False
    finally:
        archive.close()


def test_invalid_fill_evidence_and_duplicate_ids_fail_closed(tmp_path):
    archive = QuoteArchive(tmp_path / "quotes.sqlite3")
    try:
        with pytest.raises(AdverseSelectionError, match="unique"):
            estimate_adverse_selection(
                archive=archive, fills=(_fill(1), _fill(1)), instrument_id="NSE:ABC",
                session_date=T0.date(), horizons=(timedelta(seconds=1),),
                as_of=T0 + timedelta(minutes=1), max_quote_age=timedelta(seconds=2))
        with pytest.raises(AdverseSelectionError, match="valid"):
            estimate_adverse_selection(
                archive=archive, fills=(_fill(1, side="SHORT"),), instrument_id="NSE:ABC",
                session_date=T0.date(), horizons=(timedelta(seconds=1),),
                as_of=T0 + timedelta(minutes=1), max_quote_age=timedelta(seconds=2))
    finally:
        archive.close()
