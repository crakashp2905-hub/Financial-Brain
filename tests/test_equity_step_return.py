from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from financial_brain.forward_edge.market_events import EventKind, MarketEvent
from financial_brain.learning.equity_step_return import (
    EquityStepReturnError,
    ExternalCashFlow,
    PositionQuoteMark,
    ReconciledEquitySnapshot,
    compute_equity_step_return,
)


START = datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc)


def quote(identifier, instrument, at, bid, ask):
    return MarketEvent(identifier, EventKind.QUOTE, "NSE", instrument, at, at, at,
                       {"bid": float(bid), "ask": float(ask), "bid_quantity": 10,
                        "ask_quantity": 10, "volume": 100}, "KITE_CONNECT_READ_ONLY",
                       evidence_id="a" * 64)


def snapshot(identifier, minute, cash, holdings=None, marks=None, **changes):
    defaults = {
        "snapshot_id": identifier, "captured_at_utc": START + timedelta(minutes=minute),
        "cash_inr": cash, "holdings": holdings or {}, "marks": marks or {},
        "ledger_sha256": "b" * 64, "ledger_reconciled": True,
        "cash_includes_posted_costs": True,
    }
    defaults.update(changes)
    return ReconciledEquitySnapshot(**defaults)


def test_external_deposit_is_excluded_from_return_with_modified_dietz_timing():
    start = snapshot("start", 0, Decimal("1000"))
    end = snapshot("end", 10, Decimal("1100"))
    flow = ExternalCashFlow("deposit-1", Decimal("100"), START + timedelta(minutes=5), "c" * 64)

    result = compute_equity_step_return(start, end, (flow,))

    assert result.external_flows_inr == Decimal("100")
    assert result.flow_adjusted_net_pnl_inr == 0
    assert result.modified_dietz_return == 0
    assert result.reward_uses_posted_costs_once is True


def test_long_and_short_positions_use_executable_exit_side_bid_and_ask():
    long_start_mark = PositionQuoteMark("NSE:INFY", quote("l0", "NSE:INFY", START, 100, 101))
    long_end_mark = PositionQuoteMark("NSE:INFY", quote("l1", "NSE:INFY", START + timedelta(minutes=1), 110, 111))
    short_start_mark = PositionQuoteMark("NSE:TCS", quote("s0", "NSE:TCS", START, 200, 201))
    short_end_mark = PositionQuoteMark("NSE:TCS", quote("s1", "NSE:TCS", START + timedelta(minutes=1), 190, 191))
    start = snapshot("start", 0, Decimal("1000"),
                     {"NSE:INFY": 2, "NSE:TCS": -1},
                     {"NSE:INFY": long_start_mark, "NSE:TCS": short_start_mark})
    end = snapshot("end", 1, Decimal("1000"),
                   {"NSE:INFY": 2, "NSE:TCS": -1},
                   {"NSE:INFY": long_end_mark, "NSE:TCS": short_end_mark})

    result = compute_equity_step_return(start, end)

    assert result.start_equity_inr == Decimal("999")  # 1000 cash + 2*bid 100 - short at ask 201
    assert result.end_equity_inr == Decimal("1029")  # 1000 cash + 2*bid 110 - short at ask 191
    assert result.flow_adjusted_net_pnl_inr == Decimal("30")
    start_sides = {row["instrument_id"]: row["mark_side"] for row in result.start_marks}
    assert start_sides == {"NSE:INFY": "BID", "NSE:TCS": "ASK"}


def test_transaction_cost_already_posted_to_cash_is_not_deducted_twice():
    start_quote = PositionQuoteMark("NSE:INFY", quote("c0", "NSE:INFY", START, 100, 101))
    end_quote = PositionQuoteMark("NSE:INFY", quote("c1", "NSE:INFY", START + timedelta(minutes=1), 90, 91))
    start = snapshot("start", 0, 1000, {"NSE:INFY": 10}, {"NSE:INFY": start_quote})
    # One rupee cost is already included in the canonical ending cash balance.
    end = snapshot("end", 1, 999, {"NSE:INFY": 10}, {"NSE:INFY": end_quote})

    result = compute_equity_step_return(start, end)

    assert result.start_equity_inr == Decimal("2000")
    assert result.end_equity_inr == Decimal("1899")
    assert result.flow_adjusted_net_pnl_inr == Decimal("-101")


def test_missing_stale_or_future_quote_and_unreconciled_or_gross_cash_fail_closed():
    with pytest.raises(EquityStepReturnError, match="every open position"):
        snapshot("missing", 0, 100, {"NSE:INFY": 1})
    start = snapshot("start", 0, 100)
    stale = PositionQuoteMark("NSE:INFY", quote("future", "NSE:INFY", START + timedelta(minutes=2), 10, 11))
    end = snapshot("end", 1, 100, {"NSE:INFY": 1}, {"NSE:INFY": stale})
    with pytest.raises(EquityStepReturnError, match="unavailable at the equity snapshot"):
        compute_equity_step_return(start, end)
    old_mark = PositionQuoteMark("NSE:INFY", quote("old", "NSE:INFY", START, 10, 11))
    stale_end = snapshot("stale-end", 2, 100, {"NSE:INFY": 1}, {"NSE:INFY": old_mark})
    with pytest.raises(EquityStepReturnError, match="quote is stale"):
        compute_equity_step_return(start, stale_end)
    with pytest.raises(EquityStepReturnError, match="posted costs already included"):
        snapshot("gross", 0, 100, cash_includes_posted_costs=False)
    with pytest.raises(EquityStepReturnError, match="reconciled cash"):
        snapshot("unreconciled", 0, 100, ledger_reconciled=False)


def test_external_flows_must_be_unique_and_inside_the_step():
    start, end = snapshot("start", 0, 100), snapshot("end", 1, 100)
    flow = ExternalCashFlow("f", 1, START + timedelta(minutes=2), "d" * 64)
    with pytest.raises(EquityStepReturnError, match="inside the measured step"):
        compute_equity_step_return(start, end, (flow,))
