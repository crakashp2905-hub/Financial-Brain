"""Durable, timestamped instrument eligibility and exclusion-reason journal."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .data_gate import DataGateResult


class EligibilityJournalError(ValueError):
    """Eligibility evidence is malformed or conflicts with an existing record."""


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise EligibilityJournalError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class InstrumentEligibilityRecord:
    record_id: str
    session_id: str
    strategy_id: str
    instrument_id: str
    observed_at: datetime
    available_at: datetime
    decided_at: datetime
    eligible: bool
    reason_codes: tuple[str, ...]
    input_sha256: str
    payload: dict[str, Any]

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip() for value in (
                self.record_id, self.session_id, self.strategy_id, self.instrument_id)):
            raise EligibilityJournalError("record, session, strategy and instrument IDs are required")
        observed, available, decided = (
            _utc(self.observed_at, "observed_at"), _utc(self.available_at, "available_at"),
            _utc(self.decided_at, "decided_at"),
        )
        if observed > available or available > decided:
            raise EligibilityJournalError("eligibility clocks must satisfy observed <= available <= decided")
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "available_at", available)
        object.__setattr__(self, "decided_at", decided)
        if type(self.eligible) is not bool:
            raise EligibilityJournalError("eligible must be boolean")
        if not isinstance(self.reason_codes, tuple) or any(
                not isinstance(reason, str) or not reason.strip() for reason in self.reason_codes):
            raise EligibilityJournalError("reason_codes must be a tuple of nonempty strings")
        if len(set(self.reason_codes)) != len(self.reason_codes):
            raise EligibilityJournalError("reason_codes must be unique")
        if self.eligible and self.reason_codes:
            raise EligibilityJournalError("eligible records cannot contain exclusion reasons")
        if not self.eligible and not self.reason_codes:
            raise EligibilityJournalError("excluded instruments require explicit reason codes")
        if (not isinstance(self.input_sha256, str) or len(self.input_sha256) != 64
                or any(char not in "0123456789abcdef" for char in self.input_sha256)):
            raise EligibilityJournalError("input_sha256 must be lowercase SHA-256")
        if not isinstance(self.payload, dict):
            raise EligibilityJournalError("payload must be a JSON object")
        try:
            json.dumps(self.payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise EligibilityJournalError("payload must be finite canonical JSON") from exc

    def body(self) -> dict[str, Any]:
        return {
            "schema": "fb.instrument-eligibility.v1", "record_id": self.record_id,
            "session_id": self.session_id, "strategy_id": self.strategy_id,
            "instrument_id": self.instrument_id, "observed_at": self.observed_at.isoformat(),
            "available_at": self.available_at.isoformat(), "decided_at": self.decided_at.isoformat(),
            "eligible": self.eligible, "reason_codes": sorted(self.reason_codes),
            "input_sha256": self.input_sha256, "payload": self.payload,
        }

    def sha256(self) -> str:
        encoded = json.dumps(self.body(), sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def record_from_data_gate(*, record_id: str, session_id: str, strategy_id: str,
                          instrument_id: str, observed_at: datetime,
                          available_at: datetime, decided_at: datetime,
                          gate: DataGateResult, input_sha256: str,
                          payload: dict[str, Any] | None = None) -> InstrumentEligibilityRecord:
    """Bind the existing market-data gate result into the durable instrument journal."""
    if not isinstance(gate, DataGateResult):
        raise EligibilityJournalError("a DataGateResult is required")
    reasons = tuple(sorted(getattr(reason, "value", str(reason)) for reason in gate.reasons))
    return InstrumentEligibilityRecord(
        record_id, session_id, strategy_id, instrument_id, observed_at, available_at,
        decided_at, gate.eligible, reasons, input_sha256, payload if payload is not None else {},
    )


class EligibilityJournal:
    """Append-only SQLite journal with idempotent retries and as-of reads."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(self.path))
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.execute("""CREATE TABLE IF NOT EXISTS instrument_eligibility (
            record_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            instrument_id TEXT NOT NULL,
            decided_at TEXT NOT NULL,
            eligible INTEGER NOT NULL CHECK (eligible IN (0, 1)),
            record_sha256 TEXT NOT NULL,
            record_json TEXT NOT NULL
        )""")
        self._con.execute("""CREATE INDEX IF NOT EXISTS idx_instrument_eligibility_asof
            ON instrument_eligibility(session_id, strategy_id, decided_at, instrument_id)""")
        self._con.commit()

    def close(self) -> None:
        self._con.close()

    def append(self, record: InstrumentEligibilityRecord) -> bool:
        if not isinstance(record, InstrumentEligibilityRecord):
            raise EligibilityJournalError("a typed instrument eligibility record is required")
        body = record.body()
        digest = record.sha256()
        try:
            self._con.execute("BEGIN IMMEDIATE")
            previous = self._con.execute(
                "SELECT record_sha256 FROM instrument_eligibility WHERE record_id=?",
                [record.record_id],
            ).fetchone()
            if previous:
                if previous[0] != digest:
                    self._con.rollback()
                    raise EligibilityJournalError("record ID reused with conflicting content")
                self._con.commit()
                return False
            self._con.execute("INSERT INTO instrument_eligibility VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
                record.record_id, record.session_id, record.strategy_id, record.instrument_id,
                body["decided_at"], int(record.eligible), digest,
                json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False),
            ])
            self._con.commit()
        except sqlite3.Error:
            self._con.rollback()
            raise
        return True

    def records_asof(self, *, session_id: str, strategy_id: str,
                     as_of: datetime) -> list[dict[str, Any]]:
        cutoff = _utc(as_of, "as_of").isoformat()
        rows = self._con.execute(
            """SELECT record_json FROM instrument_eligibility
               WHERE session_id=? AND strategy_id=? AND decided_at<=?
               ORDER BY decided_at, instrument_id, record_id""",
            [session_id, strategy_id, cutoff],
        ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def latest_by_instrument(self, *, session_id: str, strategy_id: str,
                             as_of: datetime) -> dict[str, dict[str, Any]]:
        latest: dict[str, dict[str, Any]] = {}
        for row in self.records_asof(session_id=session_id, strategy_id=strategy_id, as_of=as_of):
            latest[row["instrument_id"]] = row
        return latest

    def summary(self, *, session_id: str, strategy_id: str, as_of: datetime) -> dict[str, Any]:
        rows = self.records_asof(session_id=session_id, strategy_id=strategy_id, as_of=as_of)
        reasons = Counter(reason for row in rows if not row["eligible"] for reason in row["reason_codes"])
        return {
            "schema": "fb.instrument-eligibility-summary.v1", "session_id": session_id,
            "strategy_id": strategy_id, "as_of": _utc(as_of, "as_of").isoformat(),
            "observations": len(rows), "eligible_count": sum(row["eligible"] for row in rows),
            "excluded_count": sum(not row["eligible"] for row in rows),
            "unique_instruments": len({row["instrument_id"] for row in rows}),
            "exclusion_reason_counts": dict(sorted(reasons.items())),
            "record_hashes": [hashlib.sha256(json.dumps(row, sort_keys=True,
                separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest() for row in rows],
        }


__all__ = ["EligibilityJournal", "EligibilityJournalError", "InstrumentEligibilityRecord",
           "record_from_data_gate"]
