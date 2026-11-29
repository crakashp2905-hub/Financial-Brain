"""Append-only ledger that counts each scheduled/performance retrain as selection.

This module records an experiment-design event; it does not train a model, alter a
champion, schedule a job, or authorize deployment. Scheduled and performance-triggered
retraining have different required evidence and both consume a new selection decision.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal


class RetrainingDecisionError(ValueError):
    """Invalid trigger, threshold, identity, timestamp or ledger chain."""


TriggerKind = Literal["SCHEDULED", "PERFORMANCE_TRIGGERED"]
Comparator = Literal["LT", "LE", "GT", "GE"]


def _utc(value: datetime, label: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise RetrainingDecisionError(f"{label} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _hash(value: str, label: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(
        char not in "0123456789abcdef" for char in value
    ):
        raise RetrainingDecisionError(f"{label} must be lowercase SHA-256")
    return value


@dataclass(frozen=True, slots=True)
class RetrainingTrigger:
    decision_id: str
    policy_family_id: str
    trigger_kind: TriggerKind
    trigger_ref: str
    requested_at: datetime
    eligible_data_cutoff: datetime
    dataset_sha256: str
    training_protocol_sha256: str
    trigger_evidence_sha256: str
    metric_name: str | None = None
    metric_value: float | None = None
    comparator: Comparator | None = None
    threshold_value: float | None = None

    def normalized(self) -> dict[str, object]:
        if not all(isinstance(value, str) and value.strip() for value in (
            self.decision_id, self.policy_family_id, self.trigger_ref,
        )):
            raise RetrainingDecisionError("decision, policy-family and trigger IDs are required")
        if self.trigger_kind not in {"SCHEDULED", "PERFORMANCE_TRIGGERED"}:
            raise RetrainingDecisionError("trigger kind must be scheduled or performance-triggered")
        requested = _utc(self.requested_at, "requested_at")
        cutoff = _utc(self.eligible_data_cutoff, "eligible_data_cutoff")
        if cutoff > requested:
            raise RetrainingDecisionError("eligible training data cutoff cannot be after retrain request")
        base: dict[str, object] = {
            "decision_id": self.decision_id.strip(), "policy_family_id": self.policy_family_id.strip(),
            "trigger_kind": self.trigger_kind, "trigger_ref": self.trigger_ref.strip(),
            "requested_at": requested.isoformat(), "eligible_data_cutoff": cutoff.isoformat(),
            "dataset_sha256": _hash(self.dataset_sha256, "dataset_sha256"),
            "training_protocol_sha256": _hash(self.training_protocol_sha256,
                                               "training_protocol_sha256"),
            "trigger_evidence_sha256": _hash(self.trigger_evidence_sha256,
                                              "trigger_evidence_sha256"),
            "metric_name": self.metric_name, "metric_value": self.metric_value,
            "comparator": self.comparator, "threshold_value": self.threshold_value,
        }
        if self.trigger_kind == "SCHEDULED":
            if any(value is not None for value in (self.metric_name, self.metric_value,
                                                    self.comparator, self.threshold_value)):
                raise RetrainingDecisionError("scheduled triggers cannot contain performance-threshold fields")
        else:
            if (not isinstance(self.metric_name, str) or not self.metric_name.strip()
                    or self.comparator not in {"LT", "LE", "GT", "GE"}
                    or self.metric_value is None or self.threshold_value is None
                    or not math.isfinite(self.metric_value) or not math.isfinite(self.threshold_value)):
                raise RetrainingDecisionError("performance triggers require a finite named metric and threshold")
            breached = {"LT": self.metric_value < self.threshold_value,
                        "LE": self.metric_value <= self.threshold_value,
                        "GT": self.metric_value > self.threshold_value,
                        "GE": self.metric_value >= self.threshold_value}[self.comparator]
            if not breached:
                raise RetrainingDecisionError("performance metric does not breach the registered trigger threshold")
        return base


class RetrainingDecisionLedger:
    """Durable SQLite event chain; each accepted trigger increments selection count."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(self.path), isolation_level=None)
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.execute("""CREATE TABLE IF NOT EXISTS retraining_selection_events (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            decision_id TEXT NOT NULL UNIQUE,
            policy_family_id TEXT NOT NULL,
            trigger_kind TEXT NOT NULL,
            trigger_ref TEXT NOT NULL,
            event_sha256 TEXT NOT NULL UNIQUE,
            previous_event_sha256 TEXT NOT NULL,
            event_json TEXT NOT NULL,
            UNIQUE(policy_family_id, trigger_kind, trigger_ref))""")
        self._con.executescript("""
            CREATE TRIGGER IF NOT EXISTS retraining_events_no_update
            BEFORE UPDATE ON retraining_selection_events BEGIN SELECT RAISE(ABORT, 'selection log is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS retraining_events_no_delete
            BEFORE DELETE ON retraining_selection_events BEGIN SELECT RAISE(ABORT, 'selection log is append-only'); END;
        """)
        self.verify()

    def close(self) -> None:
        self._con.close()

    @staticmethod
    def _event_hash(sequence: int, previous: str, body: dict[str, object]) -> str:
        raw = json.dumps({"sequence": sequence, "previous_event_sha256": previous, "event": body},
                         sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(raw.encode()).hexdigest()

    def record(self, trigger: RetrainingTrigger) -> bool:
        body = trigger.normalized()
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
        self._con.execute("BEGIN IMMEDIATE")
        try:
            old = self._con.execute(
                "SELECT event_json FROM retraining_selection_events WHERE decision_id=?",
                [body["decision_id"]]).fetchone()
            if old is not None:
                if old[0] != canonical:
                    raise RetrainingDecisionError("selection decision ID conflicts with existing trigger")
                self._con.execute("COMMIT")
                return False
            by_trigger = self._con.execute(
                "SELECT decision_id,event_json FROM retraining_selection_events "
                "WHERE policy_family_id=? AND trigger_kind=? AND trigger_ref=?",
                [body["policy_family_id"], body["trigger_kind"], body["trigger_ref"]]).fetchone()
            if by_trigger is not None:
                raise RetrainingDecisionError("same trigger reference cannot create multiple selection decisions")
            head = self._con.execute(
                "SELECT sequence,event_sha256 FROM retraining_selection_events ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            sequence = int(head[0]) + 1 if head else 1
            previous = str(head[1]) if head else "0" * 64
            digest = self._event_hash(sequence, previous, body)
            self._con.execute("""INSERT INTO retraining_selection_events
                (sequence,decision_id,policy_family_id,trigger_kind,trigger_ref,event_sha256,
                 previous_event_sha256,event_json) VALUES (?,?,?,?,?,?,?,?)""",
                [sequence, body["decision_id"], body["policy_family_id"], body["trigger_kind"],
                 body["trigger_ref"], digest, previous, canonical])
            self._con.execute("COMMIT")
            return True
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    def selection_count(self, policy_family_id: str, *, trigger_kind: TriggerKind | None = None) -> int:
        if not policy_family_id.strip():
            raise RetrainingDecisionError("policy_family_id is required")
        if trigger_kind is None:
            row = self._con.execute(
                "SELECT COUNT(*) FROM retraining_selection_events WHERE policy_family_id=?",
                [policy_family_id]).fetchone()
        else:
            if trigger_kind not in {"SCHEDULED", "PERFORMANCE_TRIGGERED"}:
                raise RetrainingDecisionError("trigger kind is invalid")
            row = self._con.execute(
                "SELECT COUNT(*) FROM retraining_selection_events WHERE policy_family_id=? AND trigger_kind=?",
                [policy_family_id, trigger_kind]).fetchone()
        return int(row[0])

    def events(self, policy_family_id: str | None = None) -> tuple[dict[str, object], ...]:
        if policy_family_id is None:
            rows = self._con.execute("SELECT * FROM retraining_selection_events ORDER BY sequence").fetchall()
        else:
            rows = self._con.execute("SELECT * FROM retraining_selection_events WHERE policy_family_id=? "
                                     "ORDER BY sequence", [policy_family_id]).fetchall()
        result = []
        for sequence, decision_id, family, kind, trigger_ref, digest, previous, event_json in rows:
            result.append({"sequence": sequence, "decision_id": decision_id,
                           "policy_family_id": family, "trigger_kind": kind,
                           "trigger_ref": trigger_ref, "event_sha256": digest,
                           "previous_event_sha256": previous,
                           "event": json.loads(event_json)})
        return tuple(result)

    def verify(self) -> bool:
        rows = self._con.execute("SELECT sequence,event_sha256,previous_event_sha256,event_json "
                                 "FROM retraining_selection_events ORDER BY sequence").fetchall()
        previous = "0" * 64
        for expected_sequence, row in enumerate(rows, start=1):
            sequence, digest, linked_previous, event_json = row
            try:
                body = json.loads(event_json)
            except json.JSONDecodeError as exc:
                raise RetrainingDecisionError("selection event JSON is corrupt") from exc
            if (sequence != expected_sequence or linked_previous != previous
                    or json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False) != event_json
                    or self._event_hash(sequence, previous, body) != digest):
                raise RetrainingDecisionError(f"selection event chain is corrupt at sequence {sequence}")
            previous = digest
        return True


__all__ = ["RetrainingDecisionError", "RetrainingDecisionLedger", "RetrainingTrigger"]
