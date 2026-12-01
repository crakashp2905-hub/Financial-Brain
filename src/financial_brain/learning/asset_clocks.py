"""Point-in-time valuation clocks for mutual-fund NAVs and ETF positions/distributions."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from financial_brain.forward_edge.market_events import EventKind, MarketEvent


class AssetClockError(ValueError):
    """An asset valuation or cash-flow event is unavailable at the decision time."""


_IST = ZoneInfo("Asia/Kolkata")


def _decimal(value: Decimal | str | int, field: str) -> Decimal:
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise AssetClockError(f"{field} must be decimal") from exc
    if not number.is_finite():
        raise AssetClockError(f"{field} must be finite")
    return number


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise AssetClockError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _hash(value: str, field: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise AssetClockError(f"{field} must be a lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class CashPayoutEvidence:
    payout_id: str
    amount_inr: Decimal
    available_at: datetime
    source_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.payout_id, str) or not self.payout_id.strip():
            raise AssetClockError("cash payout ID is required")
        amount = _decimal(self.amount_inr, "payout amount")
        if amount <= 0:
            raise AssetClockError("payout amount must be positive")
        object.__setattr__(self, "amount_inr", amount)
        object.__setattr__(self, "available_at", _utc(self.available_at, "payout availability"))
        _hash(self.source_sha256, "payout source hash")


@dataclass(frozen=True, slots=True)
class MFNAVLearningValue:
    instrument_id: str
    nav_date: date
    nav_per_unit: Decimal
    units: Decimal
    position_value_inr: Decimal
    exit_load_inr: Decimal
    redemption_receivable_inr: Decimal
    spendable_payout_inr: Decimal
    nav_observed_at: datetime
    nav_available_at: datetime
    nav_event_sha256: str
    payout_id: str | None
    evidence_sha256: str


def value_mutual_fund_at_point_in_time(*, nav_event: MarketEvent, units: Decimal | str | int,
                                       as_of: datetime, redemption_requested: bool = False,
                                       exit_load_inr: Decimal | str | int = 0,
                                       redemption_payout: CashPayoutEvidence | None = None
                                       ) -> MFNAVLearningValue:
    """Value MF units at latest locally available NAV; keep redemption receivable distinct."""
    if not isinstance(nav_event, MarketEvent) or nav_event.kind is not EventKind.NAV:
        raise AssetClockError("mutual fund valuation requires a typed NAV event")
    as_of_utc = _utc(as_of, "NAV decision time")
    if nav_event.available_at > as_of_utc:
        raise AssetClockError("NAV observation was not locally available at decision time")
    try:
        nav_date = date.fromisoformat(str(nav_event.payload["nav_date"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise AssetClockError("NAV event requires a valid effective date") from exc
    if nav_date > as_of_utc.astimezone(_IST).date():
        raise AssetClockError("future-dated NAV cannot value an earlier portfolio state")
    nav = _decimal(nav_event.payload["nav_per_unit"], "NAV per unit")
    quantity = _decimal(units, "mutual fund units")
    exit_load = _decimal(exit_load_inr, "MF exit load")
    if nav <= 0 or quantity < 0 or exit_load < 0:
        raise AssetClockError("NAV must be positive; units and exit load must be non-negative")
    value = nav * quantity
    if type(redemption_requested) is not bool:
        raise AssetClockError("redemption request state must be explicit boolean")
    if not redemption_requested and (exit_load != 0 or redemption_payout is not None):
        raise AssetClockError("exit load and payout evidence apply only to a requested redemption")
    if redemption_requested and quantity <= 0:
        raise AssetClockError("MF redemption requires positive units")
    if exit_load > value:
        raise AssetClockError("MF exit load cannot exceed gross redemption value")
    receivable = value - exit_load if redemption_requested else Decimal(0)
    spendable = Decimal(0)
    payout_id: str | None = None
    if redemption_payout is not None:
        if redemption_payout.available_at > as_of_utc:
            raise AssetClockError("MF payout is not spendable before its evidenced availability time")
        if redemption_payout.amount_inr != receivable:
            raise AssetClockError("MF payout amount must equal NAV value less exit load")
        spendable = redemption_payout.amount_inr
        receivable = Decimal(0)
        payout_id = redemption_payout.payout_id
    body = {
        "schema": "fb.learning.mf_nav_value.v1", "instrument_id": nav_event.instrument_id,
        "nav_date": nav_date.isoformat(), "nav_per_unit": str(nav), "units": str(quantity),
        "position_value_inr": str(value), "exit_load_inr": str(exit_load),
        "redemption_requested": redemption_requested,
        "redemption_receivable_inr": str(receivable), "spendable_payout_inr": str(spendable),
        "nav_event_sha256": nav_event.sha256(), "as_of_utc": as_of_utc.isoformat(),
        "payout_id": payout_id,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode()).hexdigest()
    return MFNAVLearningValue(nav_event.instrument_id, nav_date, nav, quantity, value, exit_load,
                              receivable, spendable, nav_event.event_time, nav_event.available_at,
                              nav_event.sha256(), payout_id, digest)


@dataclass(frozen=True, slots=True)
class ETFPositionValue:
    instrument_id: str
    signed_units: Decimal
    executable_side: str
    executable_price: Decimal
    quote_event_id: str
    quote_available_at: datetime
    quote_sha256: str
    signed_market_value_inr: Decimal


def value_etf_position_at_point_in_time(*, quote: MarketEvent, signed_units: Decimal | str | int,
                                        as_of: datetime,
                                        max_quote_age: timedelta = timedelta(seconds=90)
                                        ) -> ETFPositionValue:
    """Mark ETF holdings on executable-side quote, requiring depth for the whole unit count."""
    if not isinstance(quote, MarketEvent) or quote.kind is not EventKind.QUOTE:
        raise AssetClockError("ETF valuation requires a typed two-sided quote")
    as_of_utc = _utc(as_of, "ETF decision time")
    if not isinstance(max_quote_age, timedelta) or max_quote_age < timedelta(0):
        raise AssetClockError("ETF quote age limit must be non-negative")
    if quote.available_at > as_of_utc or as_of_utc - quote.available_at > max_quote_age:
        raise AssetClockError("ETF quote is unavailable or stale at decision time")
    quantity = _decimal(signed_units, "ETF signed units")
    if quantity == 0:
        raise AssetClockError("zero ETF position should not require a position valuation")
    long = quantity > 0
    price_key, size_key, side = (("bid", "bid_quantity", "BID") if long
                                 else ("ask", "ask_quantity", "ASK"))
    if price_key not in quote.payload or size_key not in quote.payload:
        raise AssetClockError("ETF executable-side price and displayed size are required")
    price = _decimal(quote.payload[price_key], "ETF executable-side price")
    depth = _decimal(quote.payload[size_key], "ETF displayed depth")
    if price <= 0 or depth < abs(quantity):
        raise AssetClockError("ETF executable-side quote depth does not cover the full position")
    return ETFPositionValue(quote.instrument_id, quantity, side, price, quote.event_id,
                            quote.available_at, quote.sha256(), price * quantity)


@dataclass(frozen=True, slots=True)
class ETFDistributionLearningValue:
    distribution_id: str
    gross_entitlement_inr: Decimal
    withholding_inr: Decimal
    net_entitlement_inr: Decimal
    receivable_inr: Decimal
    spendable_cash_inr: Decimal
    record_date: date
    ex_date: date
    payable_date: date
    evidence_sha256: str


def resolve_etf_distribution(*, distribution_id: str, record_date: date, ex_date: date,
                              payable_date: date, entitled_units: Decimal | str | int,
                              amount_per_unit: Decimal | str | int,
                              withholding_inr: Decimal | str | int,
                              entitlement_available_at: datetime, as_of: datetime,
                              entitlement_sha256: str,
                              payout: CashPayoutEvidence | None = None) -> ETFDistributionLearningValue:
    """Recognize ETF distribution entitlement as a receivable; cash only after payout evidence."""
    if not isinstance(distribution_id, str) or not distribution_id.strip():
        raise AssetClockError("ETF distribution ID is required")
    if not all(isinstance(value, date) and not isinstance(value, datetime)
               for value in (record_date, ex_date, payable_date)):
        raise AssetClockError("ETF distribution record, ex and payable dates must be dates")
    if record_date < ex_date or payable_date < record_date:
        raise AssetClockError("ETF distribution dates must satisfy ex-date <= record-date <= payable-date")
    known_at = _utc(entitlement_available_at, "distribution entitlement availability")
    as_of_utc = _utc(as_of, "distribution decision time")
    if known_at > as_of_utc or record_date > as_of_utc.astimezone(_IST).date():
        raise AssetClockError("ETF distribution entitlement is not yet known at decision time")
    units = _decimal(entitled_units, "ETF entitled units")
    amount = _decimal(amount_per_unit, "ETF distribution per unit")
    withholding = _decimal(withholding_inr, "ETF distribution withholding")
    if units < 0 or amount < 0 or withholding < 0:
        raise AssetClockError("ETF distribution units, amount and withholding must be non-negative")
    gross = units * amount
    if withholding > gross:
        raise AssetClockError("distribution withholding cannot exceed gross entitlement")
    net = gross - withholding
    receivable, spendable = net, Decimal(0)
    if payout is not None:
        if payout.available_at > as_of_utc:
            raise AssetClockError("distribution payout is not spendable before evidenced availability")
        if payout.available_at.astimezone(_IST).date() < payable_date:
            raise AssetClockError("ETF distribution payout predates its payable date")
        if payout.amount_inr != net:
            raise AssetClockError("distribution payout must reconcile to net entitlement")
        receivable, spendable = Decimal(0), payout.amount_inr
    _hash(entitlement_sha256, "distribution entitlement source hash")
    body = {
        "schema": "fb.learning.etf_distribution.v1", "distribution_id": distribution_id,
        "record_date": record_date.isoformat(), "ex_date": ex_date.isoformat(),
        "payable_date": payable_date.isoformat(), "entitled_units": str(units),
        "amount_per_unit": str(amount), "gross_entitlement_inr": str(gross),
        "withholding_inr": str(withholding), "net_entitlement_inr": str(net),
        "receivable_inr": str(receivable), "spendable_cash_inr": str(spendable),
        "entitlement_sha256": entitlement_sha256,
        "payout_sha256": None if payout is None else payout.source_sha256,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode()).hexdigest()
    return ETFDistributionLearningValue(distribution_id, gross, withholding, net, receivable,
                                        spendable, record_date, ex_date, payable_date, digest)
