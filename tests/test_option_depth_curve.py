from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.forward_edge.option_depth_curve import (
    OptionDepthError,
    OptionDepthLevel,
    OptionDepthSnapshot,
    build_option_depth_curve,
)


AS_OF = datetime(2026, 11, 30, 5, 0, tzinfo=timezone.utc)


def _snapshot():
    return OptionDepthSnapshot(
        "snapshot-1", "KITE_ARCHIVE", "a" * 64, "NSE:NIFTY",
        "NFO:NIFTY-20261231-25000-CE", AS_OF + timedelta(days=31), 25000,
        "CE", AS_OF - timedelta(milliseconds=250), AS_OF - timedelta(milliseconds=200),
        (OptionDepthLevel(100, 3), OptionDepthLevel(99, 5)),
        (OptionDepthLevel(102, 2), OptionDepthLevel(103, 4)),
    )


def _build(snapshot=None, *, quantities=(1, 2, 4, 7), max_age=1):
    return build_option_depth_curve(snapshot=snapshot or _snapshot(), as_of=AS_OF,
                                    max_quote_age_seconds=max_age, quantities=quantities)


def test_exact_contract_curve_walks_displayed_depth_and_reports_vwap_and_spread():
    result = _build()
    assert result["contract"] == {
        "underlying_id": "NSE:NIFTY", "instrument_id": "NFO:NIFTY-20261231-25000-CE",
        "expiry_at": (AS_OF + timedelta(days=31)).isoformat(),
        "strike": 25000, "option_type": "CE",
    }
    by_qty = {row["quantity"]: row for row in result["curve"]}
    assert by_qty[4]["buy"]["vwap"] == pytest.approx(102.5)
    assert by_qty[4]["sell"]["vwap"] == pytest.approx(99.75)
    assert by_qty[7]["buy"]["available"] is False
    assert by_qty[7]["buy"]["vwap"] is None
    assert result["quote_age_seconds"] == pytest.approx(.25)
    assert len(result["snapshot_sha256"]) == 64


@pytest.mark.parametrize("change, message", [
    ({"observed_at": AS_OF - timedelta(seconds=2)}, "stale"),
    ({"available_at": AS_OF + timedelta(seconds=1)}, "unavailable"),
    ({"instrument_id": "NFO:OTHER"}, None),
    ({"expiry_at": AS_OF}, "expired"),
    ({"strike": 0}, "strike"),
    ({"option_type": "XX"}, "CE/PE"),
    ({"source_sha256": "not-hash"}, "SHA-256"),
    ({"bids": (OptionDepthLevel(102, 1),)}, "best bid"),
    ({"bids": (OptionDepthLevel(100, 1), OptionDepthLevel(100, 2))}, "duplicate"),
    ({"asks": (OptionDepthLevel(101, 0),)}, "positive finite"),
])
def test_invalid_or_stale_exact_contract_depth_fails_closed(change, message):
    snapshot = replace(_snapshot(), **change)
    if message is None:  # A distinct instrument is valid only because its identity is explicit.
        result = _build(snapshot)
        assert result["contract"]["instrument_id"] == "NFO:OTHER"
    else:
        with pytest.raises(OptionDepthError, match=message):
            _build(snapshot)


def test_snapshot_requires_unique_positive_requested_sizes():
    with pytest.raises(OptionDepthError, match="distinct positive"):
        _build(quantities=(1, 1))
