from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from financial_brain.forward_edge.market_events import EventKind, MarketEvent
from financial_brain.learning.asset_clocks import (
    AssetClockError,
    CashPayoutEvidence,
    resolve_etf_distribution,
    value_etf_position_at_point_in_time,
    value_mutual_fund_at_point_in_time,
)


UTC = timezone.utc
AS_OF = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def nav_event(*, available=AS_OF, nav_date="2026-11-27"):
    at = datetime.fromisoformat(nav_date).replace(tzinfo=UTC)
    return MarketEvent("nav-event", EventKind.NAV, "AMFI", "MF:SCHEME-1", at, available,
                       available, {"nav_per_unit": 12.0, "nav_date": nav_date},
                       "AMFI_NAV_INGEST", evidence_id="a" * 64)


def quote(*, available=AS_OF, bid=99, ask=100, bid_size=100, ask_size=100):
    return MarketEvent("etf-quote", EventKind.QUOTE, "NSE", "NSE:NIFTYBEES",
                       available, available, available,
                       {"bid": bid, "ask": ask, "bid_quantity": bid_size,
                        "ask_quantity": ask_size, "volume": 1000},
                       "KITE_CONNECT_READ_ONLY", evidence_id="b" * 64)


def test_mf_nav_uses_local_availability_clock_and_redemption_receivable():
    event = nav_event(available=AS_OF + timedelta(minutes=1))
    with pytest.raises(AssetClockError, match="not locally available"):
        value_mutual_fund_at_point_in_time(nav_event=event, units=100, as_of=AS_OF)

    known_nav = nav_event()
    held = value_mutual_fund_at_point_in_time(nav_event=known_nav, units=100, as_of=AS_OF)
    assert held.position_value_inr == Decimal("1200.0")
    assert held.redemption_receivable_inr == 0
    assert held.spendable_payout_inr == 0

    redemption = value_mutual_fund_at_point_in_time(
        nav_event=known_nav, units=100, as_of=AS_OF, redemption_requested=True,
        exit_load_inr=20,
    )
    assert redemption.redemption_receivable_inr == Decimal("1180.0")
    assert redemption.spendable_payout_inr == 0
    payout = CashPayoutEvidence("mf-payout-1", Decimal("1180"),
                                AS_OF + timedelta(days=2), "c" * 64)
    with pytest.raises(AssetClockError, match="before its evidenced availability"):
        value_mutual_fund_at_point_in_time(
            nav_event=known_nav, units=100, as_of=AS_OF, redemption_requested=True,
            exit_load_inr=20, redemption_payout=payout,
        )
    paid = value_mutual_fund_at_point_in_time(
        nav_event=known_nav, units=100, as_of=AS_OF + timedelta(days=3),
        redemption_requested=True, exit_load_inr=20, redemption_payout=payout,
    )
    assert paid.redemption_receivable_inr == 0
    assert paid.spendable_payout_inr == Decimal("1180")


def test_etf_position_uses_fresh_bid_and_requires_full_executable_depth():
    long = value_etf_position_at_point_in_time(quote=quote(), signed_units=10, as_of=AS_OF)
    assert long.executable_side == "BID"
    assert long.signed_market_value_inr == Decimal("990")
    short = value_etf_position_at_point_in_time(quote=quote(), signed_units=-2, as_of=AS_OF)
    assert short.executable_side == "ASK"
    assert short.signed_market_value_inr == Decimal("-200")
    with pytest.raises(AssetClockError, match="depth does not cover"):
        value_etf_position_at_point_in_time(quote=quote(bid_size=5), signed_units=10, as_of=AS_OF)
    with pytest.raises(AssetClockError, match="unavailable or stale"):
        value_etf_position_at_point_in_time(
            quote=quote(available=AS_OF - timedelta(minutes=2)), signed_units=1, as_of=AS_OF,
        )


def test_etf_distribution_entitlement_is_receivable_until_payment_is_available():
    args = {
        "distribution_id": "dist-1", "record_date": date(2026, 11, 27),
        "ex_date": date(2026, 11, 26), "payable_date": date(2026, 12, 5),
        "entitled_units": 100, "amount_per_unit": Decimal("1.5"),
        "withholding_inr": Decimal("5"), "entitlement_available_at": AS_OF,
        "as_of": AS_OF, "entitlement_sha256": "d" * 64,
    }
    accrued = resolve_etf_distribution(**args)
    assert accrued.gross_entitlement_inr == Decimal("150.0")
    assert accrued.net_entitlement_inr == Decimal("145.0")
    assert accrued.receivable_inr == Decimal("145.0")
    assert accrued.spendable_cash_inr == 0

    payout = CashPayoutEvidence("dist-payout", Decimal("145"),
                                datetime(2026, 12, 5, 8, tzinfo=UTC), "e" * 64)
    with pytest.raises(AssetClockError, match="not spendable"):
        resolve_etf_distribution(**(args | {"payout": payout}))
    paid = resolve_etf_distribution(**(args | {
        "as_of": datetime(2026, 12, 6, 8, tzinfo=UTC), "payout": payout,
    }))
    assert paid.receivable_inr == 0
    assert paid.spendable_cash_inr == Decimal("145")


@pytest.mark.parametrize("changes, message", [
    ({"record_date": date(2026, 11, 25)}, "ex-date <= record-date"),
    ({"entitlement_available_at": AS_OF + timedelta(minutes=1)}, "not yet known"),
    ({"withholding_inr": Decimal("151")}, "cannot exceed gross"),
])
def test_invalid_distribution_clock_or_entitlement_fails_closed(changes, message):
    args = {
        "distribution_id": "dist-2", "record_date": date(2026, 11, 27),
        "ex_date": date(2026, 11, 26), "payable_date": date(2026, 12, 5),
        "entitled_units": 100, "amount_per_unit": Decimal("1.5"),
        "withholding_inr": Decimal("5"), "entitlement_available_at": AS_OF,
        "as_of": AS_OF, "entitlement_sha256": "d" * 64,
    }
    with pytest.raises(AssetClockError, match=message):
        resolve_etf_distribution(**(args | changes))
