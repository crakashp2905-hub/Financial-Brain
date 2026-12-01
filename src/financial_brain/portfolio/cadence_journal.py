"""Durable, append-only storage for frozen cadence decisions and review cursors."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from typing import Any


class CadenceJournalError(ValueError):
    """Invalid, conflicting, or tampered cadence journal evidence."""


def _canonical(value: Any) -> tuple[str, str]:
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise CadenceJournalError(f"cadence evidence is not canonical JSON: {exc}") from exc
    return encoded, hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _aware_utc(value: datetime, label: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise CadenceJournalError(f"{label} must be timezone-aware")
    return value.astimezone(timezone.utc)


class CadenceJournal:
    """Atomically persist cadence actions and their completed evaluation cursor.

    The SQLite journal prevents ordinary updates/deletes and verifies a per-account,
    per-policy hash chain before returning a cursor or accepting additional evidence.
    A privileged database owner can still rewrite the database and its schema.
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("""CREATE TABLE IF NOT EXISTS cadence_journal_events (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id TEXT NOT NULL,
            policy_sha256 TEXT NOT NULL,
            event_type TEXT NOT NULL,
            event_key TEXT NOT NULL,
            occurred_at TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            previous_event_sha256 TEXT NOT NULL,
            event_sha256 TEXT NOT NULL,
            UNIQUE(account_id, policy_sha256, event_type, event_key))""")
        self.connection.executescript("""
            CREATE TRIGGER IF NOT EXISTS cadence_journal_no_update
            BEFORE UPDATE ON cadence_journal_events BEGIN
                SELECT RAISE(ABORT, 'cadence journal is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS cadence_journal_no_delete
            BEFORE DELETE ON cadence_journal_events BEGIN
                SELECT RAISE(ABORT, 'cadence journal is append-only'); END;
        """)

    @staticmethod
    def _event_hash(previous: str, sequence: int, account_id: str, policy_sha256: str,
                    event_type: str, event_key: str, occurred_at: str, payload_sha256: str) -> str:
        _, digest = _canonical({"sequence": sequence, "account_id": account_id,
                                "policy_sha256": policy_sha256, "event_type": event_type,
                                "event_key": event_key, "occurred_at": occurred_at,
                                "payload_sha256": payload_sha256,
                                "previous_event_sha256": previous})
        return digest

    def _verify_chain(self, account_id: str, policy_sha256: str) -> list[tuple[Any, ...]]:
        rows = self.connection.execute(
            "SELECT sequence,event_type,event_key,occurred_at,payload_sha256,payload_json,"
            "previous_event_sha256,event_sha256 FROM cadence_journal_events "
            "WHERE account_id=? AND policy_sha256=? ORDER BY sequence",
            (account_id, policy_sha256),
        ).fetchall()
        previous = "0" * 64
        for sequence, event_type, event_key, occurred_at, payload_sha, payload_json, prior, event_sha in rows:
            try:
                payload = json.loads(payload_json)
            except (TypeError, ValueError) as exc:
                raise CadenceJournalError("cadence journal payload is invalid JSON") from exc
            _, actual_payload_sha = _canonical(payload)
            expected = self._event_hash(previous, sequence, account_id, policy_sha256,
                                        event_type, event_key, occurred_at, actual_payload_sha)
            if actual_payload_sha != payload_sha or prior != previous or event_sha != expected:
                raise CadenceJournalError(f"cadence journal hash chain is corrupt at sequence {sequence}")
            previous = event_sha
        return rows

    def _append(self, *, account_id: str, policy_sha256: str, event_type: str,
                event_key: str, occurred_at: datetime, payload: dict[str, Any]) -> bool:
        encoded, payload_sha = _canonical(payload)
        stamp = _aware_utc(occurred_at, "event timestamp").isoformat()
        existing = self.connection.execute(
            "SELECT payload_sha256 FROM cadence_journal_events WHERE account_id=? AND policy_sha256=? "
            "AND event_type=? AND event_key=?",
            (account_id, policy_sha256, event_type, event_key),
        ).fetchone()
        if existing is not None:
            if existing[0] != payload_sha:
                raise CadenceJournalError("cadence event identity conflicts with prior evidence")
            return False
        head = self.connection.execute(
            "SELECT event_sha256 FROM cadence_journal_events WHERE account_id=? AND policy_sha256=? "
            "ORDER BY sequence DESC LIMIT 1", (account_id, policy_sha256),
        ).fetchone()
        previous = head[0] if head else "0" * 64
        sequence = int(self.connection.execute(
            "SELECT COALESCE(MAX(sequence),0)+1 FROM cadence_journal_events"
        ).fetchone()[0])
        event_sha = self._event_hash(previous, sequence, account_id, policy_sha256,
                                     event_type, event_key, stamp, payload_sha)
        self.connection.execute(
            "INSERT INTO cadence_journal_events(account_id,policy_sha256,event_type,event_key,occurred_at,"
            "payload_sha256,payload_json,previous_event_sha256,event_sha256) VALUES(?,?,?,?,?,?,?,?,?)",
            (account_id, policy_sha256, event_type, event_key, stamp, payload_sha, encoded, previous, event_sha),
        )
        return True

    def append_audit(self, *, account_id: str, audit: Any) -> int:
        """Persist decisions and checkpoint atomically; return number of inserted rows."""
        if not isinstance(account_id, str) or not account_id.strip():
            raise CadenceJournalError("account_id is required")
        policy_sha = getattr(audit, "policy_sha256", None)
        decisions = getattr(audit, "decisions", None)
        as_of = getattr(audit, "as_of", None)
        if (not isinstance(policy_sha, str) or len(policy_sha) != 64
                or any(char not in "0123456789abcdef" for char in policy_sha)
                or not isinstance(decisions, tuple) or not isinstance(as_of, datetime)):
            raise CadenceJournalError("audit must contain a policy hash and immutable decisions")
        if (not isinstance(audit.decisions_sha256, str) or len(audit.decisions_sha256) != 64
                or any(char not in "0123456789abcdef" for char in audit.decisions_sha256)):
            raise CadenceJournalError("audit decisions hash must be a lowercase SHA-256")
        stamp = _aware_utc(as_of, "audit as_of")
        if self.connection.in_transaction:
            raise CadenceJournalError("append_audit requires a connection outside an active transaction")
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self._verify_chain(account_id, policy_sha)
            cursor = self._cursor(account_id=account_id, policy_sha256=policy_sha)
            if cursor is not None and stamp < cursor:
                raise CadenceJournalError("cadence checkpoint cannot move backwards")
            decision_rows = []
            seen: set[str] = set()
            for decision in decisions:
                if decision.action_id in seen:
                    raise CadenceJournalError("audit contains duplicate action IDs")
                seen.add(decision.action_id)
                decision_rows.append({
                    "kind": decision.kind.value,
                    "action_id": decision.action_id,
                    "occurred_at": _aware_utc(decision.occurred_at, "decision timestamp").isoformat(),
                    "priority": decision.priority,
                    "position_id": decision.position_id,
                    "exit_event_idempotency_key": decision.exit_event_idempotency_key,
                    "exit_event_sha256": decision.exit_event_sha256,
                })
            _, expected_report_sha = _canonical({"policy_sha256": policy_sha,
                                                 "as_of": stamp.isoformat(),
                                                 "decisions": decision_rows,
                                                 "promotion_allowed": False})
            if expected_report_sha != audit.decisions_sha256:
                raise CadenceJournalError("cadence audit digest does not match its decisions")
            inserted = 0
            for decision, payload in zip(decisions, decision_rows):
                inserted += self._append(account_id=account_id, policy_sha256=policy_sha,
                                         event_type="DECISION", event_key=decision.action_id,
                                         occurred_at=decision.occurred_at, payload=payload)
            checkpoint = {"as_of": stamp.isoformat(), "decisions_sha256": audit.decisions_sha256}
            inserted += self._append(account_id=account_id, policy_sha256=policy_sha,
                                     event_type="CHECKPOINT", event_key=stamp.isoformat(),
                                     occurred_at=stamp, payload=checkpoint)
            self.connection.commit()
            return inserted
        except Exception:
            self.connection.rollback()
            raise

    def _cursor(self, *, account_id: str, policy_sha256: str) -> datetime | None:
        row = self.connection.execute(
            "SELECT occurred_at FROM cadence_journal_events WHERE account_id=? AND policy_sha256=? "
            "AND event_type='CHECKPOINT' ORDER BY sequence DESC LIMIT 1",
            (account_id, policy_sha256),
        ).fetchone()
        return datetime.fromisoformat(row[0]) if row else None

    def cursor(self, *, account_id: str, policy_sha256: str) -> datetime | None:
        """Return the last committed evaluation time after validating the event chain."""
        self._verify_chain(account_id, policy_sha256)
        return self._cursor(account_id=account_id, policy_sha256=policy_sha256)


__all__ = ["CadenceJournal", "CadenceJournalError"]
