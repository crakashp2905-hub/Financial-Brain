"""Append-only causal event stream for sequential paper-learning episodes."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any

from financial_brain.forward_edge.market_events import EventKind, MarketEvent


class LearningEventError(ValueError):
    """A learning event is malformed, noncausal, conflicting or corrupt."""


class LearningEventKind(StrEnum):
    QUOTE = "QUOTE"
    BAR_UPDATE = "BAR_UPDATE"
    BAR_CLOSE = "BAR_CLOSE"
    TRADE = "TRADE"
    FILL = "FILL"
    CANCEL = "CANCEL"
    REJECTION = "REJECTION"
    HALT = "HALT"
    CORPORATE_ACTION = "CORPORATE_ACTION"
    CASH_FLOW = "CASH_FLOW"
    MODEL_UPDATE = "MODEL_UPDATE"
    VALUATION_REWARD = "VALUATION_REWARD"
    OTHER = "OTHER"


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise LearningEventError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _normalize(value: Any) -> Any:
    if isinstance(value, datetime):
        return _utc(value, "event payload time").isoformat()
    if isinstance(value, Mapping):
        return {str(key): _normalize(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (tuple, list)):
        return [_normalize(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        raise LearningEventError("event payload numbers must be finite")
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise LearningEventError(f"unsupported event payload type {type(value).__name__}")


def _canonical(value: object) -> str:
    try:
        return json.dumps(_normalize(value), sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        if isinstance(exc, LearningEventError):
            raise
        raise LearningEventError("event payload is not canonical JSON") from exc


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class LearningEvent:
    event_id: str
    kind: LearningEventKind
    instrument_id: str
    event_time_utc: datetime
    available_at_utc: datetime
    source_id: str
    source_sha256: str
    payload: Mapping[str, Any]

    def __post_init__(self) -> None:
        if not isinstance(self.kind, LearningEventKind):
            raise LearningEventError("kind must use LearningEventKind")
        if not all(isinstance(value, str) and value.strip() for value in
                   (self.event_id, self.instrument_id, self.source_id)):
            raise LearningEventError("event, instrument and source identities are required")
        if len(self.source_sha256) != 64 or any(char not in "0123456789abcdef" for char in self.source_sha256):
            raise LearningEventError("source_sha256 must be lowercase SHA-256")
        event_time = _utc(self.event_time_utc, "event_time_utc")
        available = _utc(self.available_at_utc, "available_at_utc")
        if not isinstance(self.payload, Mapping):
            raise LearningEventError("payload must be a mapping")
        canonical_payload = json.loads(_canonical(self.payload))
        object.__setattr__(self, "event_time_utc", event_time)
        object.__setattr__(self, "available_at_utc", available)
        object.__setattr__(self, "payload", MappingProxyType(canonical_payload))

    def body(self) -> dict[str, Any]:
        return {"event_id": self.event_id, "kind": self.kind.value, "instrument_id": self.instrument_id,
                "event_time_utc": self.event_time_utc.isoformat(),
                "available_at_utc": self.available_at_utc.isoformat(), "source_id": self.source_id,
                "source_sha256": self.source_sha256, "payload": dict(self.payload)}

    @property
    def event_sha256(self) -> str:
        return _sha(_canonical(self.body()))

    @classmethod
    def from_market_event(cls, event: MarketEvent) -> "LearningEvent":
        if not isinstance(event, MarketEvent):
            raise LearningEventError("MarketEvent required for market event normalization")
        if event.kind is EventKind.QUOTE:
            kind = LearningEventKind.QUOTE
        elif event.kind is EventKind.BAR:
            kind = LearningEventKind.BAR_CLOSE if event.payload.get("complete", True) else LearningEventKind.BAR_UPDATE
        elif event.kind is EventKind.TICK:
            kind = LearningEventKind.TRADE if event.payload.get("quantity") is not None else LearningEventKind.OTHER
        elif event.kind is EventKind.HALT:
            kind = LearningEventKind.HALT
        elif event.kind is EventKind.CORPORATE_ACTION:
            kind = LearningEventKind.CORPORATE_ACTION
        elif event.kind is EventKind.BROKER_UPDATE:
            order_state = str(event.payload.get("state", "")).upper()
            if order_state in {"FILLED", "PARTIAL", "PARTIALLY_FILLED"}:
                kind = LearningEventKind.FILL
            elif order_state in {"CANCELLED", "CANCELED"}:
                kind = LearningEventKind.CANCEL
            elif order_state in {"REJECTED", "REJECT"}:
                kind = LearningEventKind.REJECTION
            else:
                kind = LearningEventKind.OTHER
        else:
            kind = LearningEventKind.OTHER
        return cls(event.event_id, kind, event.instrument_id, event.event_time, event.available_at,
                   event.source, event.sha256(), event.payload)


class LearningEventStream:
    """SQLite WAL event chain ordered by local availability, not exchange event time."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(self.path), timeout=10, isolation_level=None)
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.executescript("""
        CREATE TABLE IF NOT EXISTS learning_events (
            sequence INTEGER PRIMARY KEY,
            event_id TEXT NOT NULL UNIQUE,
            available_at_utc TEXT NOT NULL,
            event_json TEXT NOT NULL,
            previous_sha256 TEXT NOT NULL,
            event_sha256 TEXT NOT NULL UNIQUE
        );
        CREATE TRIGGER IF NOT EXISTS learning_events_no_update BEFORE UPDATE ON learning_events
        BEGIN SELECT RAISE(ABORT,'learning events are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS learning_events_no_delete BEFORE DELETE ON learning_events
        BEGIN SELECT RAISE(ABORT,'learning events are immutable'); END;
        """)
        self.verify()

    def close(self) -> None:
        self._con.close()

    def append(self, event: LearningEvent) -> bool:
        if not isinstance(event, LearningEvent):
            raise LearningEventError("typed LearningEvent is required")
        encoded = _canonical(event.body())
        self._con.execute("BEGIN IMMEDIATE")
        try:
            prior = self._con.execute(
                "SELECT event_json,event_sha256 FROM learning_events WHERE event_id=?", (event.event_id,)
            ).fetchone()
            if prior:
                if prior[0] != encoded:
                    raise LearningEventError("event ID reused with conflicting event content")
                self.verify()
                self._con.execute("COMMIT")
                return False
            tail = self._con.execute(
                "SELECT sequence,available_at_utc,event_sha256 FROM learning_events "
                "ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            sequence = 0 if tail is None else int(tail[0]) + 1
            previous_hash = "0" * 64 if tail is None else str(tail[2])
            if tail is not None and event.available_at_utc.isoformat() < str(tail[1]):
                raise LearningEventError("event availability order cannot move backwards")
            chain_hash = _sha(previous_hash + encoded)
            self._con.execute("INSERT INTO learning_events VALUES (?,?,?,?,?,?)",
                              (sequence, event.event_id, event.available_at_utc.isoformat(), encoded,
                               previous_hash, chain_hash))
            self._con.execute("COMMIT")
            return True
        except Exception:
            if self._con.in_transaction:
                self._con.execute("ROLLBACK")
            raise

    def verify(self) -> dict[str, str | int]:
        previous_hash = "0" * 64
        rows = self._con.execute(
            "SELECT sequence,event_id,available_at_utc,event_json,previous_sha256,event_sha256 "
            "FROM learning_events ORDER BY sequence"
        ).fetchall()
        previous_available = ""
        for expected_sequence, row in enumerate(rows):
            sequence, event_id, available_at, encoded, prior, digest = row
            try:
                body = json.loads(encoded)
            except json.JSONDecodeError as exc:
                raise LearningEventError("learning event stream contains invalid JSON") from exc
            if (sequence != expected_sequence or body.get("event_id") != event_id
                    or body.get("available_at_utc") != available_at or prior != previous_hash
                    or (previous_available and available_at < previous_available)
                    or _sha(previous_hash + encoded) != digest):
                raise LearningEventError("learning event stream hash chain or availability ordering is corrupt")
            previous_hash = digest
            previous_available = available_at
        return {"events": len(rows), "head_sha256": previous_hash, "integrity": "VALID"}

    def records(self) -> tuple[dict[str, Any], ...]:
        self.verify()
        return tuple(json.loads(row[0]) for row in self._con.execute(
            "SELECT event_json FROM learning_events ORDER BY sequence"
        ))


__all__ = ["LearningEvent", "LearningEventError", "LearningEventKind", "LearningEventStream"]
