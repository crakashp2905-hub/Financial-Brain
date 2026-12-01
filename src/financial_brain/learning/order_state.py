"""Canonical learning order-state projection from the durable OMS journal.

The OMS remains the write-ahead source of truth. This module verifies its hash chain,
normalizes the broker/order vocabulary, and rejects impossible or regressing histories.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from financial_brain.execution.oms.journal import Journal
from financial_brain.learning.event_stream import LearningEvent, LearningEventKind


class OrderStateError(ValueError):
    """OMS evidence cannot produce a valid canonical learner order history."""


class LearningOrderState(StrEnum):
    NEW = "NEW"
    ACK = "ACK"
    PARTIAL = "PARTIAL"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    UNKNOWN = "UNKNOWN"


_OMS_TO_LEARNING = {
    "NEW": LearningOrderState.NEW,
    "AWAITING_APPROVAL": LearningOrderState.NEW,
    "APPROVED": LearningOrderState.NEW,
    "SUBMITTED": LearningOrderState.UNKNOWN,
    "UNKNOWN": LearningOrderState.UNKNOWN,
    "OPEN": LearningOrderState.ACK,
    "PARTIAL": LearningOrderState.PARTIAL,
    "FILLED": LearningOrderState.FILLED,
    "CANCELLED": LearningOrderState.CANCELLED,
    "EXPIRED": LearningOrderState.CANCELLED,
    "REJECTED": LearningOrderState.REJECTED,
    "REJECTED_RISK": LearningOrderState.REJECTED,
    "NOT_FOUND": LearningOrderState.REJECTED,
}
_ALLOWED = {
    None: {LearningOrderState.NEW, LearningOrderState.UNKNOWN, LearningOrderState.REJECTED},
    LearningOrderState.NEW: {LearningOrderState.NEW, LearningOrderState.UNKNOWN,
                              LearningOrderState.ACK, LearningOrderState.CANCELLED,
                              LearningOrderState.REJECTED},
    LearningOrderState.UNKNOWN: {LearningOrderState.UNKNOWN, LearningOrderState.ACK,
                                 LearningOrderState.PARTIAL, LearningOrderState.FILLED,
                                 LearningOrderState.CANCELLED, LearningOrderState.REJECTED},
    LearningOrderState.ACK: {LearningOrderState.PARTIAL, LearningOrderState.FILLED,
                             LearningOrderState.CANCELLED, LearningOrderState.REJECTED},
    LearningOrderState.PARTIAL: {LearningOrderState.PARTIAL, LearningOrderState.FILLED,
                                 LearningOrderState.CANCELLED},
}


@dataclass(frozen=True, slots=True)
class LearningOrderUpdate:
    client_id: str
    instrument_id: str
    source_sequence: int
    occurred_at: datetime
    state: LearningOrderState
    filled_quantity: int
    order_quantity: int
    source_event_sha256: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": "fb.learning_order_update.v1", "client_id": self.client_id,
            "instrument_id": self.instrument_id,
            "source_sequence": self.source_sequence, "occurred_at": self.occurred_at.isoformat(),
            "state": self.state.value, "filled_quantity": self.filled_quantity,
            "order_quantity": self.order_quantity, "source_event_sha256": self.source_event_sha256,
        }


def read_learning_order_updates(journal: Journal, client_id: str) -> tuple[LearningOrderUpdate, ...]:
    """Verify and map one order's complete OMS event history into learner states."""
    if not isinstance(journal, Journal) or not client_id.strip():
        raise OrderStateError("a durable OMS journal and client ID are required")
    integrity = journal.verify()
    if integrity.get("ok") is not True:
        raise OrderStateError("OMS write-ahead journal hash chain is invalid")
    updates: list[LearningOrderUpdate] = []
    previous_state: LearningOrderState | None = None
    previous_fill = 0
    previous_at: datetime | None = None
    for event in journal.events():
        if event["client_id"] != client_id:
            continue
        raw = event["payload"]
        try:
            occurred_at = datetime.fromisoformat(event["at"])
            oms_state = str(raw["state"])
            state = _OMS_TO_LEARNING[oms_state]
            filled, quantity = raw["filled_qty"], raw["qty"]
            instrument_id = f"{raw['exchange']}:{raw['symbol']}"
        except (KeyError, TypeError, ValueError) as exc:
            raise OrderStateError("OMS journal contains malformed order-state evidence") from exc
        if occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
            raise OrderStateError("OMS order event timestamp must be timezone-aware")
        if (raw.get("client_id") != client_id or type(filled) is not int or type(quantity) is not int
                or quantity <= 0 or not 0 <= filled <= quantity):
            raise OrderStateError("OMS order identity or fill quantities are inconsistent")
        if previous_at is not None and occurred_at < previous_at:
            raise OrderStateError("OMS order timestamps regress in write-ahead sequence")
        if state not in _ALLOWED.get(previous_state, set()):
            raise OrderStateError(f"illegal canonical order transition: {previous_state} -> {state.value}")
        if filled < previous_fill:
            raise OrderStateError("cumulative order fills cannot decrease")
        if state is LearningOrderState.PARTIAL and not 0 < filled < quantity:
            raise OrderStateError("PARTIAL requires a positive fill below the order quantity")
        if state is LearningOrderState.FILLED and filled != quantity:
            raise OrderStateError("FILLED must reconcile to full order quantity")
        source_body = json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False)
        updates.append(LearningOrderUpdate(
            client_id=client_id, instrument_id=instrument_id,
            source_sequence=event["seq"], occurred_at=occurred_at,
            state=state, filled_quantity=filled, order_quantity=quantity,
            source_event_sha256=hashlib.sha256(source_body.encode()).hexdigest()))
        previous_state, previous_fill, previous_at = state, filled, occurred_at
    return tuple(updates)


def to_learning_events(updates: tuple[LearningOrderUpdate, ...]) -> tuple[LearningEvent, ...]:
    """Convert verified OMS updates to appendable causal learning events."""
    if not isinstance(updates, tuple) or any(not isinstance(row, LearningOrderUpdate) for row in updates):
        raise OrderStateError("typed OMS-derived order updates are required")
    events: list[LearningEvent] = []
    for row in updates:
        if row.state in {LearningOrderState.PARTIAL, LearningOrderState.FILLED}:
            kind = LearningEventKind.FILL
        elif row.state is LearningOrderState.CANCELLED:
            kind = LearningEventKind.CANCEL
        elif row.state is LearningOrderState.REJECTED:
            kind = LearningEventKind.REJECTION
        else:
            kind = LearningEventKind.OTHER
        events.append(LearningEvent(
            event_id=f"oms:{row.client_id}:{row.source_sequence}", kind=kind,
            instrument_id=row.instrument_id, event_time_utc=row.occurred_at,
            available_at_utc=row.occurred_at, source_id="OMS_DURABLE_WAL",
            source_sha256=row.source_event_sha256,
            payload={"client_id": row.client_id, "order_state": row.state.value,
                     "filled_quantity": row.filled_quantity,
                     "order_quantity": row.order_quantity,
                     "source_sequence": row.source_sequence}))
    return tuple(events)


__all__ = ["LearningOrderState", "LearningOrderUpdate", "OrderStateError",
           "read_learning_order_updates", "to_learning_events"]
