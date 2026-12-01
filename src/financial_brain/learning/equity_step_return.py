"""Flow-adjusted, post-cost learner returns from reconciled cash and quote marks."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from typing import Mapping

from financial_brain.forward_edge.market_events import EventKind, MarketEvent


class EquityStepReturnError(ValueError):
    """A learning return lacks complete, point-in-time equity evidence."""


def _decimal(value: Decimal | str | int, field: str) -> Decimal:
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise EquityStepReturnError(f"{field} must be a decimal") from exc
    if not parsed.is_finite():
        raise EquityStepReturnError(f"{field} must be finite")
    return parsed


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise EquityStepReturnError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _sha(value: str, field: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise EquityStepReturnError(f"{field} must be a lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class PositionQuoteMark:
    instrument_id: str
    event: MarketEvent

    def __post_init__(self) -> None:
        if not self.instrument_id.strip() or not isinstance(self.event, MarketEvent):
            raise EquityStepReturnError("position mark needs an instrument and typed market event")
        if self.event.kind is not EventKind.QUOTE or self.event.instrument_id != self.instrument_id:
            raise EquityStepReturnError("position mark must cite a same-instrument quote event")
        payload = self.event.payload
        try:
            bid = _decimal(payload["bid"], "quote bid")
            ask = _decimal(payload["ask"], "quote ask")
        except (KeyError, TypeError) as exc:
            raise EquityStepReturnError("executable position marks require a two-sided bid/ask quote") from exc
        if bid <= 0 or ask < bid:
            raise EquityStepReturnError("position quote must be positive and uncrossed")
        if not self.event.evidence_id:
            raise EquityStepReturnError("position quote must carry immutable source evidence")

    def mark_for(self, signed_quantity: int, *, available_by: datetime,
                 max_age: timedelta) -> tuple[Decimal, str]:
        if type(signed_quantity) is not int or signed_quantity == 0:
            raise EquityStepReturnError("position mark quantity must be a nonzero signed whole unit")
        if self.event.available_at > available_by:
            raise EquityStepReturnError("position quote was unavailable at the equity snapshot time")
        if available_by - self.event.available_at > max_age:
            raise EquityStepReturnError("position quote is stale for the configured equity mark age")
        side = "BID" if signed_quantity > 0 else "ASK"
        return _decimal(self.event.payload["bid" if signed_quantity > 0 else "ask"], "executable-side mark"), side


@dataclass(frozen=True, slots=True)
class ReconciledEquitySnapshot:
    snapshot_id: str
    captured_at_utc: datetime
    cash_inr: Decimal
    holdings: Mapping[str, int]
    marks: Mapping[str, PositionQuoteMark]
    ledger_sha256: str
    ledger_reconciled: bool
    cash_includes_posted_costs: bool
    max_mark_age_seconds: int = 90

    def __post_init__(self) -> None:
        if not self.snapshot_id.strip():
            raise EquityStepReturnError("equity snapshot ID is required")
        captured = _utc(self.captured_at_utc, "snapshot capture time")
        object.__setattr__(self, "captured_at_utc", captured)
        cash = _decimal(self.cash_inr, "reconciled cash")
        if cash < 0:
            raise EquityStepReturnError("equity snapshot cash cannot be negative")
        if self.ledger_reconciled is not True or self.cash_includes_posted_costs is not True:
            raise EquityStepReturnError("equity return requires reconciled cash with posted costs already included")
        if type(self.max_mark_age_seconds) is not int or self.max_mark_age_seconds < 0:
            raise EquityStepReturnError("maximum quote-mark age must be a non-negative integer")
        _sha(self.ledger_sha256, "ledger hash")
        if set(self.holdings) - set(self.marks):
            raise EquityStepReturnError("every open position needs a contemporaneous executable-side quote mark")
        if any(not isinstance(key, str) or not key.strip() or type(value) is not int
               for key, value in self.holdings.items()):
            raise EquityStepReturnError("holdings require instrument IDs and signed whole-unit quantities")
        if any(not isinstance(value, PositionQuoteMark) or value.instrument_id != key
               for key, value in self.marks.items()):
            raise EquityStepReturnError("position marks must match their instrument keys")
        object.__setattr__(self, "cash_inr", cash)
        object.__setattr__(self, "holdings", MappingProxyType(dict(self.holdings)))
        object.__setattr__(self, "marks", MappingProxyType(dict(self.marks)))

    def marked_equity(self) -> tuple[Decimal, tuple[dict[str, object], ...]]:
        value = self.cash_inr
        marks: list[dict[str, object]] = []
        for instrument, quantity in sorted(self.holdings.items()):
            if quantity == 0:
                continue
            mark, side = self.marks[instrument].mark_for(
                quantity, available_by=self.captured_at_utc,
                max_age=timedelta(seconds=self.max_mark_age_seconds))
            position_value = mark * quantity
            value += position_value
            marks.append({
                "instrument_id": instrument,
                "quantity": quantity,
                "mark_price_inr": str(mark),
                "mark_side": side,
                "market_value_inr": str(position_value),
                "quote_event_id": self.marks[instrument].event.event_id,
                "quote_event_sha256": self.marks[instrument].event.sha256(),
                "quote_evidence_id": self.marks[instrument].event.evidence_id,
                "quote_available_at_utc": self.marks[instrument].event.available_at.isoformat(),
            })
        if value < 0:
            raise EquityStepReturnError("marked equity cannot be negative")
        return value, tuple(marks)


@dataclass(frozen=True, slots=True)
class ExternalCashFlow:
    flow_id: str
    amount_inr: Decimal
    occurred_at_utc: datetime
    evidence_sha256: str

    def __post_init__(self) -> None:
        if not self.flow_id.strip():
            raise EquityStepReturnError("cash flow ID is required")
        object.__setattr__(self, "amount_inr", _decimal(self.amount_inr, "external cash flow"))
        object.__setattr__(self, "occurred_at_utc", _utc(self.occurred_at_utc, "cash flow time"))
        _sha(self.evidence_sha256, "cash flow evidence hash")


@dataclass(frozen=True, slots=True)
class EquityStepReturn:
    start_snapshot_id: str
    end_snapshot_id: str
    start_equity_inr: Decimal
    end_equity_inr: Decimal
    external_flows_inr: Decimal
    flow_adjusted_net_pnl_inr: Decimal
    modified_dietz_return: Decimal
    start_marks: tuple[dict[str, object], ...]
    end_marks: tuple[dict[str, object], ...]
    evidence_sha256: str
    reward_uses_posted_costs_once: bool


def compute_equity_step_return(start: ReconciledEquitySnapshot, end: ReconciledEquitySnapshot,
                               external_flows: tuple[ExternalCashFlow, ...] = ()) -> EquityStepReturn:
    """Compute after-cost, external-flow-adjusted equity return for one learner step.

    Modified Dietz weights each signed external flow by its fraction of the step
    remaining after it occurred. Cash in each snapshot must already include posted
    ledger costs; this function therefore never deducts fees a second time.
    """
    if not isinstance(start, ReconciledEquitySnapshot) or not isinstance(end, ReconciledEquitySnapshot):
        raise EquityStepReturnError("step return requires reconciled equity snapshots")
    duration = (end.captured_at_utc - start.captured_at_utc).total_seconds()
    if duration <= 0:
        raise EquityStepReturnError("equity step snapshots must advance in time")
    if len({flow.flow_id for flow in external_flows}) != len(external_flows):
        raise EquityStepReturnError("external cash flow IDs must be unique")
    if any(flow.occurred_at_utc <= start.captured_at_utc or flow.occurred_at_utc > end.captured_at_utc
           for flow in external_flows):
        raise EquityStepReturnError("external cash flows must occur inside the measured step")
    start_equity, start_marks = start.marked_equity()
    end_equity, end_marks = end.marked_equity()
    flows = sum((flow.amount_inr for flow in external_flows), Decimal(0))
    weighted_flows = sum((flow.amount_inr * Decimal(str(
        (end.captured_at_utc - flow.occurred_at_utc).total_seconds() / duration
    )) for flow in external_flows), Decimal(0))
    capital_base = start_equity + weighted_flows
    if capital_base <= 0:
        raise EquityStepReturnError("flow-weighted step capital base must be positive")
    pnl = end_equity - start_equity - flows
    rate = pnl / capital_base
    payload = {
        "start_snapshot_id": start.snapshot_id, "end_snapshot_id": end.snapshot_id,
        "start_ledger_sha256": start.ledger_sha256, "end_ledger_sha256": end.ledger_sha256,
        "start_equity_inr": str(start_equity), "end_equity_inr": str(end_equity),
        "external_flow_ids": [flow.flow_id for flow in external_flows],
        "external_flows_inr": str(flows), "flow_adjusted_net_pnl_inr": str(pnl),
        "modified_dietz_return": str(rate), "start_marks": start_marks, "end_marks": end_marks,
        "cost_treatment": "POSTED_IN_RECONCILED_CASH_NO_SECOND_DEDUCTION",
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode("utf-8")).hexdigest()
    return EquityStepReturn(start.snapshot_id, end.snapshot_id, start_equity, end_equity,
                            flows, pnl, rate, start_marks, end_marks, digest, True)
