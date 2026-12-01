from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from financial_brain.features.etf_intraday_screen import (
    ETFIntradayScreenPolicy,
    screen_opening_range_candidate,
)
from financial_brain.features.etf_liquidity import ETFDailyLiquidityObservation
from financial_brain.features.etf_pricing import resolve_etf_paper_price
from financial_brain.forward_edge.execution import (
    OrderIntent,
    Quote,
    marketable_limit,
    multi_leg_executable,
)
from financial_brain.forward_edge.market_data import normalize_kite_quote

UTC = timezone.utc
NOW = datetime(2026, 11, 13, 4, 20, tzinfo=UTC)
OPEN = datetime(2026, 11, 13, 3, 45, tzinfo=UTC)
SESSION = date(2026, 11, 13)


@pytest.mark.parametrize("product", ["EQUITY", "OPTION"])
@pytest.mark.parametrize("side,bid,ask,bid_qty,ask_qty", [
    ("SELL", None, D("100.05"), 10, 10),
    ("BUY", D("100.00"), None, 10, 10),
    ("SELL", D("100.00"), D("100.05"), 0, 10),
    ("BUY", D("100.00"), D("100.05"), 10, 0),
])
def test_equity_and_option_execution_gates_reject_missing_sides_and_depth(
        product, side, bid, ask, bid_qty, ask_qty) -> None:
    quote = Quote(NOW, bid, ask, bid_qty, ask_qty, "fixture", "NSE")
    intent = OrderIntent(f"NSE:{product}-CONTRACT", side, 1, NOW - timedelta(seconds=1), D("0.05"))
    result = marketable_limit(intent, [quote], timedelta(0))
    assert result.status == "MISSED"
    assert result.filled_qty == 0
    assert result.reason == "INVALID_OR_MISSING_TWO_SIDED_QUOTE"


@pytest.mark.parametrize("legs", [
    [(None, D("100"), 2, 2)],
    [(D("100"), None, 2, 2)],
    [(D("99"), D("100"), 0, 2)],
    [(D("99"), D("100"), 2, 0)],
])
def test_multi_leg_options_gate_rejects_one_sided_or_zero_depth(legs) -> None:
    executable, reason = multi_leg_executable(legs)
    assert executable is False
    assert reason.startswith("LEG_0_")


def _etf_quote(*, bid: float = 99.99, ask: float = 100.01, quantity: int = 1000,
               event_time: datetime = NOW - timedelta(seconds=1)):
    return normalize_kite_quote(
        "BSE:ETF1", {
            "timestamp": event_time.isoformat(), "last_price": 100.0, "volume": 10_000,
            "depth": {"buy": [{"price": bid, "quantity": quantity}],
                      "sell": [{"price": ask, "quantity": quantity}]},
        }, received_at=event_time,
    )


def test_etf_stale_ltp_and_zero_depth_remain_unpriced() -> None:
    stale = resolve_etf_paper_price(
        _etf_quote(event_time=NOW - timedelta(minutes=1)), venue="BSE", instrument_id="BSE:ETF1",
        decision_time=NOW, max_quote_age=timedelta(seconds=5))
    no_depth = resolve_etf_paper_price(
        _etf_quote(quantity=0), venue="BSE", instrument_id="BSE:ETF1",
        decision_time=NOW, max_quote_age=timedelta(seconds=5))
    assert stale["reason"] == "STALE_QUOTE" and stale["fill_created"] is False
    assert no_depth["reason"] == "NO_EXECUTABLE_TWO_SIDED_DEPTH" and no_depth["fill_created"] is False


def _etf_screen(quote):
    bars = []
    for index in range(7):
        start = OPEN + timedelta(minutes=5 * index)
        close = 102.0 if index == 6 else 100.0
        bars.append({
            "venue": "BSE", "instrument_id": "BSE:ETF1", "session_date": SESSION.isoformat(),
            "interval_minutes": 5, "bucket_start": start.isoformat(),
            "available_at": (start + timedelta(minutes=5)).isoformat(),
            "open": 100.0, "high": max(101.0, close), "low": 99.0, "close": close,
            "source_event_ids": [f"bar-{index}"], "input_sha256": f"{index + 1:064x}",
        })
    daily = tuple(ETFDailyLiquidityObservation(
        date(2026, 11, 10 + index), 100.0 + index, 1_000_000.0 + 100_000 * index,
        f"{index + 20:064x}") for index in range(3))
    policy = ETFIntradayScreenPolicy(
        intended_notional_inr=100, other_round_trip_cost_bps=1,
        max_quote_age=timedelta(seconds=3), max_session_gap_fraction=0,
        max_stale_quote_fraction=0, max_participation_fraction=0.1,
        max_estimated_all_in_cost_bps=20, min_top_depth_multiple=1,
    )
    return screen_opening_range_candidate(
        bars=bars, venue="BSE", instrument_id="BSE:ETF1", session_date=SESSION,
        session_open=OPEN, session_close=OPEN + timedelta(minutes=375), as_of=NOW,
        daily=daily, quotes=(quote,), expected_sessions=tuple(row.session_date for row in daily),
        policy=policy,
    )


@pytest.mark.parametrize("quote,expected", [
    (_etf_quote(bid=97.0, ask=103.0), "LIQUIDITY_OR_COST_LIMIT_NOT_MET"),
    (_etf_quote(quantity=1), "TWO_SIDED_TOP_DEPTH_INSUFFICIENT"),
])
def test_etf_spread_expansion_and_illiquid_top_depth_reject_candidate(quote, expected) -> None:
    candidate = _etf_screen(quote)
    assert candidate.status == "REJECTED_OR_NO_SIGNAL"
    assert candidate.direction is None
    assert expected in candidate.reasons
    assert candidate.orders_authorized is False
