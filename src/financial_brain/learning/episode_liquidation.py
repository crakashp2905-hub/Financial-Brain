"""Evidence-bounded episode close valuation with explicit unresolved positions."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from enum import StrEnum

from financial_brain.forward_edge.market_events import EventKind, MarketEvent


class EpisodeLiquidationError(ValueError):
    """Episode close inputs are malformed or not point-in-time safe."""


class CloseStatus(StrEnum):
    QUOTED_FULL_EXIT = "QUOTED_FULL_EXIT"
    QUOTED_PARTIAL_EXIT = "QUOTED_PARTIAL_EXIT"
    UNKNOWN_MARK = "UNKNOWN_MARK"
    UNSETTLED_POSITION = "UNSETTLED_POSITION"


def _decimal(value: Decimal | str | int | float, field: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise EpisodeLiquidationError(f"{field} must be decimal") from exc
    if not result.is_finite():
        raise EpisodeLiquidationError(f"{field} must be finite")
    return result


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise EpisodeLiquidationError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class EpisodePosition:
    instrument_id: str
    signed_quantity: Decimal
    quote: MarketEvent | None
    settlement_resolved: bool

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, str) or not self.instrument_id.strip():
            raise EpisodeLiquidationError("position instrument ID is required")
        quantity = _decimal(self.signed_quantity, "signed position quantity")
        if quantity == 0:
            raise EpisodeLiquidationError("zero-quantity positions must be omitted")
        object.__setattr__(self, "signed_quantity", quantity)
        if self.quote is not None and not isinstance(self.quote, MarketEvent):
            raise EpisodeLiquidationError("exit mark must be a typed market event")
        if type(self.settlement_resolved) is not bool:
            raise EpisodeLiquidationError("settlement status must be explicit")


@dataclass(frozen=True, slots=True)
class PositionCloseValue:
    instrument_id: str
    status: CloseStatus
    signed_quantity: Decimal
    quoted_exit_quantity: Decimal
    unresolved_quantity: Decimal
    exit_side: str | None
    exit_price: Decimal | None
    signed_exit_value: Decimal | None
    quote_event_id: str | None
    quote_sha256: str | None
    settlement_resolved: bool
    reason: str | None


@dataclass(frozen=True, slots=True)
class EpisodeCloseReport:
    episode_id: str
    close_time_utc: datetime
    positions: tuple[PositionCloseValue, ...]
    quoted_exit_value: Decimal
    unresolved_instruments: tuple[str, ...]
    reward_eligible: bool
    broker_fill_observed: bool
    report_sha256: str


def resolve_episode_liquidation(*, episode_id: str, close_time_utc: datetime,
                                positions: tuple[EpisodePosition, ...],
                                max_quote_age: timedelta = timedelta(seconds=90)) -> EpisodeCloseReport:
    """Value feasible simulated exits at bid/ask; never assert a broker fill.

    Displayed bid/ask size caps the quantity considered executable. Missing,
    stale, future, unsettled or depth-limited residuals remain unresolved and
    block reward eligibility.
    """
    if not isinstance(episode_id, str) or not episode_id.strip():
        raise EpisodeLiquidationError("episode ID is required")
    close_at = _utc(close_time_utc, "episode close time")
    if not isinstance(max_quote_age, timedelta) or max_quote_age < timedelta(0):
        raise EpisodeLiquidationError("maximum quote age must be non-negative")
    if not isinstance(positions, tuple):
        raise EpisodeLiquidationError("positions must be an ordered tuple")
    ids = [position.instrument_id for position in positions]
    if len(set(ids)) != len(ids):
        raise EpisodeLiquidationError("episode positions must have unique instrument IDs")
    rows: list[PositionCloseValue] = []
    unresolved: list[str] = []
    total = Decimal(0)
    for position in positions:
        if not isinstance(position, EpisodePosition):
            raise EpisodeLiquidationError("episode position must be typed")
        quote = position.quote
        if not position.settlement_resolved:
            rows.append(PositionCloseValue(position.instrument_id, CloseStatus.UNSETTLED_POSITION,
                                           position.signed_quantity, Decimal(0),
                                           abs(position.signed_quantity), None, None, None,
                                           None if quote is None else quote.event_id,
                                           None if quote is None else quote.sha256(), False,
                                           "settlement/assignment state unresolved"))
            unresolved.append(position.instrument_id)
            continue
        if (quote is None or quote.kind is not EventKind.QUOTE
                or quote.instrument_id != position.instrument_id
                or quote.available_at > close_at
                or close_at - quote.available_at > max_quote_age):
            rows.append(PositionCloseValue(position.instrument_id, CloseStatus.UNKNOWN_MARK,
                                           position.signed_quantity, Decimal(0),
                                           abs(position.signed_quantity), None, None, None,
                                           None if quote is None else quote.event_id,
                                           None if quote is None else quote.sha256(), True,
                                           "missing, mismatched, unavailable, or stale exit quote"))
            unresolved.append(position.instrument_id)
            continue
        payload = quote.payload
        long_position = position.signed_quantity > 0
        price_key, size_key, side = (("bid", "bid_quantity", "BID") if long_position
                                     else ("ask", "ask_quantity", "ASK"))
        if price_key not in payload or size_key not in payload:
            rows.append(PositionCloseValue(position.instrument_id, CloseStatus.UNKNOWN_MARK,
                                           position.signed_quantity, Decimal(0),
                                           abs(position.signed_quantity), side, None, None,
                                           quote.event_id, quote.sha256(), True,
                                           "executable-side price or displayed size missing"))
            unresolved.append(position.instrument_id)
            continue
        price = _decimal(payload[price_key], "exit-side price")
        displayed = _decimal(payload[size_key], "displayed exit quantity")
        if price <= 0 or displayed < 0:
            raise EpisodeLiquidationError("exit price must be positive and displayed size non-negative")
        quantity = min(abs(position.signed_quantity), displayed)
        residual = abs(position.signed_quantity) - quantity
        signed_value = price * quantity * (Decimal(1) if long_position else Decimal(-1))
        status = CloseStatus.QUOTED_FULL_EXIT if residual == 0 else CloseStatus.QUOTED_PARTIAL_EXIT
        rows.append(PositionCloseValue(position.instrument_id, status, position.signed_quantity,
                                       quantity, residual, side, price, signed_value,
                                       quote.event_id, quote.sha256(), True,
                                       None if residual == 0 else "displayed depth insufficient for full exit"))
        total += signed_value
        if residual > 0:
            unresolved.append(position.instrument_id)
    body = {
        "schema": "fb.learning.episode_close_report.v1",
        "episode_id": episode_id, "close_time_utc": close_at.isoformat(),
        "positions": [{
            "instrument_id": row.instrument_id, "status": row.status.value,
            "signed_quantity": str(row.signed_quantity),
            "quoted_exit_quantity": str(row.quoted_exit_quantity),
            "unresolved_quantity": str(row.unresolved_quantity), "exit_side": row.exit_side,
            "exit_price": None if row.exit_price is None else str(row.exit_price),
            "signed_exit_value": None if row.signed_exit_value is None else str(row.signed_exit_value),
            "quote_event_id": row.quote_event_id, "quote_sha256": row.quote_sha256,
            "settlement_resolved": row.settlement_resolved, "reason": row.reason,
        } for row in rows],
        "quoted_exit_value": str(total), "unresolved_instruments": sorted(unresolved),
        "reward_eligible": not unresolved, "broker_fill_observed": False,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode()).hexdigest()
    return EpisodeCloseReport(episode_id, close_at, tuple(rows), total,
                              tuple(sorted(unresolved)), not unresolved, False, digest)
