from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from dataclasses import replace
from decimal import Decimal as D

import pytest

from financial_brain.forward_edge.execution import OrderIntent, Quote
from financial_brain.forward_edge.matched_execution import (
    MatchedExecutionError,
    MatchedExecutionSession,
    compare_matched_execution_sessions,
)

T0 = datetime(2025, 1, 2, 9, 15, tzinfo=timezone.utc)


def _session(*, side: str = "BUY", quotes: tuple[Quote, ...] | None = None,
             trades: tuple[tuple[datetime, D, int], ...] | None = None) -> MatchedExecutionSession:
    if quotes is None:
        quotes = (
            Quote(T0 + timedelta(milliseconds=100), D("100.00"), D("100.05"), 10, 10,
                  "KITE_PAPER", "NSE", "q1", "e1"),
            Quote(T0 + timedelta(milliseconds=700), D("100.05"), D("100.10"), 10, 10,
                  "KITE_PAPER", "NSE", "q2", "e2"),
        )
    if trades is None:
        trade_price = D("99.95") if side == "BUY" else D("100.10")
        trades = ((T0 + timedelta(milliseconds=300), trade_price, 4),)
    intent = OrderIntent("NSE:RELIANCE", side, 10, T0, D("0.05"))
    return MatchedExecutionSession(
        date(2025, 1, 2), "NSE:RELIANCE", intent, quotes, trades,
        timedelta(milliseconds=50), timedelta(milliseconds=500), D("2"), D("10"), "a" * 64,
    )


def test_matched_policies_share_arrival_and_retain_partial_fills_and_costs() -> None:
    report = compare_matched_execution_sessions(sessions=(_session(),))
    row = report["sessions"][0]

    assert report["summary"]["session_count"] == 1
    assert report["summary"]["cost_comparable_count"] == 1
    assert report["summary"]["winner_declared"] is False
    assert report["promotion_inference_allowed"] is False
    assert row["same_quotes_and_arrival"] is True
    assert row["arrival_price"] == "100.05"
    assert row["marketable_limit"]["filled_qty"] == 10
    assert row["passive_then_marketable"]["filled_qty"] == 10
    assert "PASSIVE_PARTIAL+FALLBACK_FILLED" == row["passive_then_marketable"]["reason"]
    assert row["marketable_limit"]["all_in_cost"] is not None
    assert row["passive_then_marketable"]["all_in_cost"] is not None
    assert report["report_sha256"] == compare_matched_execution_sessions(
        sessions=(_session(),))["report_sha256"]


def test_no_eligible_quote_stays_an_explicit_miss() -> None:
    report = compare_matched_execution_sessions(sessions=(_session(quotes=()),))
    row = report["sessions"][0]
    assert row["arrival_price"] is None
    assert row["marketable_limit"]["status"] == "MISSED"
    assert row["passive_then_marketable"]["status"] == "MISSED"
    assert row["cost_comparable"] is False
    assert report["summary"]["cost_comparable_count"] == 0


def test_passive_leg_does_not_use_trades_before_its_price_quote_arrives() -> None:
    quotes = (
        Quote(T0 + timedelta(milliseconds=400), D("100.00"), D("100.05"), 10, 10),
        Quote(T0 + timedelta(seconds=10), D("100.05"), D("100.10"), 10, 10),
    )
    trades = ((T0 + timedelta(milliseconds=200), D("99.95"), 10),)
    row = compare_matched_execution_sessions(sessions=(_session(quotes=quotes, trades=trades),))["sessions"][0]
    assert row["marketable_limit"]["filled_qty"] == 10
    assert row["passive_then_marketable"]["filled_qty"] == 0
    assert row["passive_then_marketable"]["status"] == "MISSED"


def test_quotes_outside_maximum_wait_are_treated_as_missing() -> None:
    late = Quote(T0 + timedelta(seconds=10), D("100.00"), D("100.05"), 10, 10)
    original = _session(quotes=(late,), trades=())
    constrained = MatchedExecutionSession(
        original.session, original.instrument, original.intent, original.quotes, original.trades,
        original.latency, original.passive_window, original.fee_bps,
        original.adverse_selection_bps, original.source_sha256, timedelta(seconds=1),
    )
    row = compare_matched_execution_sessions(sessions=(constrained,))["sessions"][0]
    assert row["arrival_price"] is None
    assert row["marketable_limit"]["status"] == "MISSED"
    assert row["passive_then_marketable"]["status"] == "MISSED"


def test_sell_side_shortfall_sign_and_shared_input_supported() -> None:
    row = compare_matched_execution_sessions(sessions=(_session(side="SELL"),))["sessions"][0]
    assert row["arrival_price"] == "100.00"
    assert row["same_quotes_and_arrival"] is True
    assert row["marketable_limit"]["filled_qty"] == 10
    assert row["passive_then_marketable"]["filled_qty"] == 10


@pytest.mark.parametrize("change", [
    {"source_sha256": "z" * 64},
    {"fee_bps": D("-1")},
    {"passive_window": timedelta(0)},
])
def test_invalid_evidence_and_policy_parameters_fail_closed(change) -> None:
    row = _session()
    with pytest.raises(MatchedExecutionError):
        compare_matched_execution_sessions(sessions=(MatchedExecutionSession(
            row.session, row.instrument, row.intent, row.quotes, row.trades, row.latency,
            change.get("passive_window", row.passive_window), change.get("fee_bps", row.fee_bps),
            row.adverse_selection_bps, change.get("source_sha256", row.source_sha256)),))


def test_duplicate_instrument_session_fails_closed() -> None:
    with pytest.raises(MatchedExecutionError, match="unique"):
        compare_matched_execution_sessions(sessions=(_session(), _session()))


def test_malformed_quote_size_and_naive_trade_clock_fail_closed() -> None:
    row = _session()
    malformed_quote = replace(row.quotes[0], bid_qty=True)
    bad_quotes = (malformed_quote,) + row.quotes[1:]
    with pytest.raises(MatchedExecutionError, match="integer"):
        compare_matched_execution_sessions(sessions=(replace(row, quotes=bad_quotes),))
    naive_trade = ((datetime(2025, 1, 2, 9, 15, 1), D("99.95"), 10),)
    with pytest.raises(MatchedExecutionError, match="timezone-aware"):
        compare_matched_execution_sessions(sessions=(replace(row, trades=naive_trade),))
