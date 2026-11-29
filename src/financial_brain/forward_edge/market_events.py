"""Normalized, timestamp-explicit market event envelope (FE-0033).

Events preserve source clocks and identity. The type does not imply that a value
was independently observed; provenance belongs in ``source`` and ``evidence_id``.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Mapping


class MarketEventError(ValueError):
    """Market event is malformed or violates its clock/identity contract."""


class EventKind(StrEnum):
    TICK = "tick"
    QUOTE = "quote"
    BOOK_DEPTH = "book_depth"
    BAR = "bar"
    NAV = "nav"
    HALT = "halt"
    AUCTION = "auction"
    CORPORATE_ACTION = "corporate_action"
    BROKER_UPDATE = "broker_update"


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise MarketEventError(f"{field} must be timezone aware")
    return value.astimezone(timezone.utc)


def _finite_number(value: Any, field: str, *, allow_zero: bool = True) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MarketEventError(f"{field} must be numeric")
    number = float(value)
    if not number == number or number in (float("inf"), float("-inf")) or (not allow_zero and number <= 0):
        raise MarketEventError(f"{field} must be finite" + (" and positive" if not allow_zero else ""))
    return number


def _freeze_payload(value: Any) -> Any:
    """Deep-freeze canonical JSON values so a source event cannot change after hashing."""
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise MarketEventError("payload object keys must be strings")
        return MappingProxyType({key: _freeze_payload(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_payload(item) for item in value)
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise MarketEventError("payload numbers must be finite")
        return value
    raise MarketEventError(f"unsupported payload value type: {type(value).__name__}")


def _thaw_payload(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_payload(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_payload(item) for item in value]
    return value


@dataclass(frozen=True)
class MarketEvent:
    event_id: str
    kind: EventKind
    venue: str
    instrument_id: str
    event_time: datetime
    received_at: datetime
    available_at: datetime
    payload: Mapping[str, Any]
    source: str
    sequence: int | None = None
    decision_time: datetime | None = None
    evidence_id: str | None = None
    source_at: datetime | None = None
    exchange_at: datetime | None = None
    published_at: datetime | None = None
    computed_at: datetime | None = None

    def __post_init__(self) -> None:
        if not all(isinstance(x, str) and x.strip() for x in
                   (self.event_id, self.venue, self.instrument_id, self.source)):
            raise MarketEventError("event id, venue, instrument and source are required")
        try:
            kind = EventKind(self.kind)
        except ValueError as exc:
            raise MarketEventError(f"unsupported event kind {self.kind!r}") from exc
        object.__setattr__(self, "kind", kind)
        for name in ("event_time", "received_at", "available_at"):
            object.__setattr__(self, name, _utc(getattr(self, name), name))
        for name in ("decision_time", "source_at", "exchange_at", "published_at", "computed_at"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, _utc(value, name))
        if self.published_at is not None and self.published_at > self.available_at:
            raise MarketEventError("event cannot be available to strategy before publication")
        if self.computed_at is not None and self.computed_at < self.available_at:
            raise MarketEventError("computed event cannot precede its available inputs")
        if self.sequence is not None and (type(self.sequence) is not int or self.sequence < 0):
            raise MarketEventError("sequence must be a non-negative integer")
        if not isinstance(self.payload, Mapping):
            raise MarketEventError("payload must be an object")
        # Snapshot before field-level validation; later mutations of caller-owned nested
        # objects cannot change the accepted event or its content hash.
        object.__setattr__(self, "payload", _freeze_payload(dict(self.payload)))
        self._validate_payload()
        if self.decision_time is not None and max(
                self.available_at, self.computed_at or self.available_at) > self.decision_time:
            raise MarketEventError("event was not available at the stated decision_time")

    def _validate_payload(self) -> None:
        p = self.payload
        if self.kind == EventKind.TICK:
            _finite_number(p.get("price"), "price", allow_zero=False)
            if "quantity" in p and _finite_number(p["quantity"], "quantity") < 0:
                raise MarketEventError("quantity must be non-negative")
        elif self.kind == EventKind.QUOTE:
            bid = _finite_number(p.get("bid"), "bid", allow_zero=False)
            ask = _finite_number(p.get("ask"), "ask", allow_zero=False)
            if bid > ask:
                raise MarketEventError("bid cannot exceed ask")
            for key in ("bid_quantity", "ask_quantity"):
                if key in p and _finite_number(p[key], key) < 0:
                    raise MarketEventError(f"{key} must be non-negative")
        elif self.kind == EventKind.BOOK_DEPTH:
            for side in ("bids", "asks"):
                levels = p.get(side)
                if not isinstance(levels, (list, tuple)):
                    raise MarketEventError(f"{side} must be a list of price/quantity levels")
                prior = None
                for level in levels:
                    if not isinstance(level, (list, tuple)) or len(level) != 2:
                        raise MarketEventError("depth level must be (price, quantity)")
                    price = _finite_number(level[0], "depth price", allow_zero=False)
                    quantity = _finite_number(level[1], "depth quantity")
                    if quantity < 0 or (prior is not None and ((side == "bids" and price > prior) or
                                                               (side == "asks" and price < prior))):
                        raise MarketEventError("depth levels must be non-negative and price sorted")
                    prior = price
        elif self.kind == EventKind.BAR:
            values = {key: _finite_number(p.get(key), key, allow_zero=key == "volume")
                      for key in ("open", "high", "low", "close", "volume")}
            if "complete" in p and type(p["complete"]) is not bool:
                raise MarketEventError("bar complete marker must be boolean")
            if values["volume"] < 0 or values["high"] < max(values["open"], values["close"], values["low"]) or \
                    values["low"] > min(values["open"], values["close"], values["high"]):
                raise MarketEventError("bar OHLCV is inconsistent")
        elif self.kind is EventKind.NAV:
            _finite_number(p.get("nav_per_unit"), "nav_per_unit", allow_zero=False)
            nav_date = p.get("nav_date")
            if not isinstance(nav_date, str):
                raise MarketEventError("NAV event requires an ISO nav_date")
            try:
                date.fromisoformat(nav_date)
            except ValueError as exc:
                raise MarketEventError("NAV event requires an ISO nav_date") from exc
        elif self.kind is EventKind.HALT:
            if p.get("status") not in {"HALTED", "RESUMED"}:
                raise MarketEventError("halt event status must be HALTED or RESUMED")
        elif self.kind in (EventKind.AUCTION, EventKind.CORPORATE_ACTION, EventKind.BROKER_UPDATE):
            if not p:
                raise MarketEventError(f"{self.kind.value} payload cannot be empty")

    def as_dict(self) -> dict[str, Any]:
        result = {"event_id": self.event_id, "kind": self.kind.value, "venue": self.venue,
                "instrument_id": self.instrument_id, "event_time": self.event_time.isoformat(),
                "received_at": self.received_at.isoformat(), "available_at": self.available_at.isoformat(),
                "decision_time": self.decision_time.isoformat() if self.decision_time else None,
                "sequence": self.sequence, "source": self.source, "evidence_id": self.evidence_id,
                "payload": _thaw_payload(self.payload)}
        # Preserve legacy event hashes unless a source explicitly supplies these separate clocks.
        for name in ("source_at", "exchange_at", "published_at", "computed_at"):
            value = getattr(self, name)
            if value is not None:
                result[name] = value.isoformat()
        return result

    def sha256(self) -> str:
        raw = json.dumps(self.as_dict(), sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MarketEvent":
        fields = dict(data)
        for key in ("event_time", "received_at", "available_at", "decision_time",
                    "source_at", "exchange_at", "published_at", "computed_at"):
            if fields.get(key) is not None:
                fields[key] = datetime.fromisoformat(fields[key])
        return cls(**fields)
