"""Append-only incident response and strategy-disable controls for paper trading.

Each incident has an accountable owner, a classified severity/category, explicit
containment, and either independently verified repair or permanent strategy
disablement before it can close. Active incidents block new paper exposure.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any


INCIDENT_CATEGORIES = frozenset({
    "DATA", "SIGNAL", "RISK", "EXECUTION", "ACCOUNTING", "SECURITY", "OPERATIONS",
})
SEVERITIES = frozenset({"LOW", "MEDIUM", "HIGH", "CRITICAL"})
CONTAINMENT_ACTIONS = frozenset({
    "STRATEGY_DISABLED", "ACCOUNT_HALTED", "RISK_REDUCED", "DATA_SOURCE_QUARANTINED",
})
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_GENESIS = "0" * 64


class IncidentLifecycleError(ValueError):
    """Invalid incident classification, transition, or tampered journal."""


class IncidentLifecycleLedger:
    """Tamper-evident incident lifecycle backed by a caller-owned SQLite connection."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._con = connection
        self._lock = threading.RLock()
        self._con.execute(
            """CREATE TABLE IF NOT EXISTS strategy_incident_events (
                sequence INTEGER PRIMARY KEY,
                event_id TEXT NOT NULL UNIQUE,
                previous_hash TEXT NOT NULL,
                event_json TEXT NOT NULL,
                event_hash TEXT NOT NULL UNIQUE
            )"""
        )
        self._con.commit()

    @staticmethod
    def _hash(previous_hash: str, event_json: str) -> str:
        return hashlib.sha256(f"{previous_hash}:{event_json}".encode("utf-8")).hexdigest()

    @staticmethod
    def _time(value: datetime) -> str:
        if value.tzinfo is None or value.utcoffset() is None:
            raise IncidentLifecycleError("incident event time must be timezone-aware")
        return value.astimezone(timezone.utc).isoformat()

    @staticmethod
    def _evidence(value: str, name: str) -> str:
        if not isinstance(value, str) or not _SHA256.fullmatch(value):
            raise IncidentLifecycleError(f"{name} must be lowercase SHA-256")
        return value

    @staticmethod
    def _identity(value: str, name: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise IncidentLifecycleError(f"{name} is required")
        return value.strip()

    def _replay(self) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], str, int]:
        rows = self._con.execute(
            "SELECT sequence,event_id,previous_hash,event_json,event_hash "
            "FROM strategy_incident_events ORDER BY sequence"
        ).fetchall()
        previous = _GENESIS
        incidents: dict[str, dict[str, Any]] = {}
        records: list[dict[str, Any]] = []
        for expected, (sequence, event_id, previous_hash, encoded, event_hash) in enumerate(rows, 1):
            if sequence != expected or previous_hash != previous:
                raise IncidentLifecycleError("incident journal sequence or predecessor mismatch")
            if self._hash(previous_hash, encoded) != event_hash:
                raise IncidentLifecycleError("incident journal hash mismatch")
            try:
                event = json.loads(encoded)
            except json.JSONDecodeError as exc:
                raise IncidentLifecycleError("incident journal event is invalid JSON") from exc
            if event.get("event_id") != event_id:
                raise IncidentLifecycleError("incident journal event identity mismatch")
            incident_id = event.get("incident_id")
            kind = event.get("kind")
            if kind == "OPEN":
                if incident_id in incidents:
                    raise IncidentLifecycleError("incident opened more than once")
                incidents[incident_id] = {
                    **event,
                    "state": "OPEN",
                    "containment": None,
                    "fixed_by": None,
                    "permanently_disabled": False,
                }
            else:
                current = incidents.get(incident_id)
                if current is None or current["state"] in {"CLOSED", "CLOSED_DISABLED"}:
                    raise IncidentLifecycleError("incident event references a non-active incident")
                if kind == "CONTAIN":
                    if current["containment"] is not None:
                        raise IncidentLifecycleError("incident containment is immutable once recorded")
                    current["containment"] = event["action"]
                    current["state"] = "CONTAINED"
                    if event["action"] == "STRATEGY_DISABLED":
                        current["permanently_disabled"] = True
                elif kind == "FIX_VERIFIED":
                    if current["containment"] is None:
                        raise IncidentLifecycleError("incident repair cannot be verified before containment")
                    if event["verified_by"] == current["owner_id"]:
                        raise IncidentLifecycleError("incident repair verifier must differ from its owner")
                    current["fixed_by"] = event["verified_by"]
                    current["state"] = "FIX_VERIFIED"
                elif kind == "CLOSE":
                    if current["state"] == "FIX_VERIFIED":
                        current["state"] = "CLOSED"
                    elif current["permanently_disabled"]:
                        current["state"] = "CLOSED_DISABLED"
                    else:
                        raise IncidentLifecycleError("incident cannot close without verified repair or disablement")
                else:
                    raise IncidentLifecycleError("unknown incident lifecycle event")
                current["last_event_id"] = event_id
                current["updated_at"] = event["occurred_at"]
            records.append(event)
            previous = event_hash
        return records, incidents, previous, len(rows)

    def _append(self, event: dict[str, Any]) -> bool:
        encoded = json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False)
        event_id = event["event_id"]
        with self._lock:
            self._con.execute("BEGIN IMMEDIATE")
            try:
                prior = self._con.execute(
                    "SELECT event_json FROM strategy_incident_events WHERE event_id=?", [event_id]
                ).fetchone()
                if prior is not None:
                    if prior[0] != encoded:
                        raise IncidentLifecycleError("incident event ID reused with changed content")
                    self._con.commit()
                    return False
                _, incidents, previous, sequence = self._replay()
                self._validate_next(event, incidents)
                digest = self._hash(previous, encoded)
                self._con.execute(
                    "INSERT INTO strategy_incident_events VALUES (?,?,?,?,?)",
                    [sequence + 1, event_id, previous, encoded, digest],
                )
                self._con.commit()
            except Exception:
                self._con.rollback()
                raise
        return True

    @staticmethod
    def _validate_next(event: dict[str, Any], incidents: dict[str, dict[str, Any]]) -> None:
        incident_id = event["incident_id"]
        kind = event["kind"]
        current = incidents.get(incident_id)
        if kind == "OPEN":
            if current is not None:
                raise IncidentLifecycleError("incident ID has already been opened")
            return
        if current is None or current["state"] in {"CLOSED", "CLOSED_DISABLED"}:
            raise IncidentLifecycleError("incident event references a non-active incident")
        previous_at = current.get("updated_at", current["occurred_at"])
        if event["occurred_at"] < previous_at:
            raise IncidentLifecycleError("incident lifecycle timestamps cannot move backwards")
        if kind == "CONTAIN":
            if current["state"] != "OPEN" or current["containment"] is not None:
                raise IncidentLifecycleError("incident can only be contained once from OPEN")
        elif kind == "FIX_VERIFIED":
            if current["state"] != "CONTAINED":
                raise IncidentLifecycleError("incident fix requires prior containment")
            if event["verified_by"] == current["owner_id"]:
                raise IncidentLifecycleError("incident repair verifier must differ from its owner")
        elif kind == "CLOSE":
            if current["state"] != "FIX_VERIFIED" and not (
                current["state"] == "CONTAINED" and current["permanently_disabled"]
            ):
                raise IncidentLifecycleError("incident cannot close without verified repair or disablement")
        else:
            raise IncidentLifecycleError("unknown incident lifecycle event")

    def open_incident(
        self, *, incident_id: str, category: str, severity: str, owner_id: str,
        strategy_sha256: str, summary: str, evidence_sha256: str,
        occurred_at: datetime, event_id: str,
    ) -> bool:
        incident_id = self._identity(incident_id, "incident_id")
        owner_id = self._identity(owner_id, "owner_id")
        summary = self._identity(summary, "incident summary")
        event_id = self._identity(event_id, "event_id")
        if category not in INCIDENT_CATEGORIES or severity not in SEVERITIES:
            raise IncidentLifecycleError("incident category or severity is not classified")
        if strategy_sha256 != "*":
            self._evidence(strategy_sha256, "strategy_sha256")
        self._evidence(evidence_sha256, "evidence_sha256")
        _, incidents, _, _ = self._replay()
        if incident_id in incidents:
            prior = incidents[incident_id]
            candidate = (category, severity, owner_id, strategy_sha256, summary, evidence_sha256)
            existing = tuple(prior[key] for key in (
                "category", "severity", "owner_id", "strategy_sha256", "summary", "evidence_sha256"
            ))
            if candidate == existing:
                return False
            raise IncidentLifecycleError("incident ID reused with changed classification or evidence")
        return self._append({
            "kind": "OPEN", "event_id": event_id, "incident_id": incident_id,
            "category": category, "severity": severity, "owner_id": owner_id,
            "strategy_sha256": strategy_sha256, "summary": summary,
            "evidence_sha256": evidence_sha256, "occurred_at": self._time(occurred_at),
        })

    def contain(self, *, incident_id: str, action: str, actor_id: str,
                evidence_sha256: str, occurred_at: datetime, event_id: str) -> bool:
        if action not in CONTAINMENT_ACTIONS:
            raise IncidentLifecycleError("containment action is not classified")
        _, incidents, _, _ = self._replay()
        current = incidents.get(incident_id)
        if current is None or current["state"] != "OPEN":
            raise IncidentLifecycleError("only an open incident can be contained")
        return self._append({
            "kind": "CONTAIN", "event_id": self._identity(event_id, "event_id"),
            "incident_id": incident_id, "action": action,
            "actor_id": self._identity(actor_id, "actor_id"),
            "evidence_sha256": self._evidence(evidence_sha256, "evidence_sha256"),
            "occurred_at": self._time(occurred_at),
        })

    def verify_fix(self, *, incident_id: str, verified_by: str, verification_sha256: str,
                   occurred_at: datetime, event_id: str) -> bool:
        _, incidents, _, _ = self._replay()
        current = incidents.get(incident_id)
        if current is None or current["state"] != "CONTAINED":
            raise IncidentLifecycleError("incident fix requires prior containment")
        verifier = self._identity(verified_by, "verified_by")
        if verifier == current["owner_id"]:
            raise IncidentLifecycleError("incident repair verifier must differ from its owner")
        return self._append({
            "kind": "FIX_VERIFIED", "event_id": self._identity(event_id, "event_id"),
            "incident_id": incident_id, "verified_by": verifier,
            "verification_sha256": self._evidence(verification_sha256, "verification_sha256"),
            "occurred_at": self._time(occurred_at),
        })

    def close(self, *, incident_id: str, actor_id: str, evidence_sha256: str,
              occurred_at: datetime, event_id: str) -> bool:
        _, incidents, _, _ = self._replay()
        current = incidents.get(incident_id)
        if current is None or current["state"] not in {"FIX_VERIFIED", "CONTAINED"}:
            raise IncidentLifecycleError("incident close requires verified repair or permanent disablement")
        if current["state"] == "CONTAINED" and not current["permanently_disabled"]:
            raise IncidentLifecycleError("incident cannot close before verified repair or disablement")
        return self._append({
            "kind": "CLOSE", "event_id": self._identity(event_id, "event_id"),
            "incident_id": incident_id, "actor_id": self._identity(actor_id, "actor_id"),
            "evidence_sha256": self._evidence(evidence_sha256, "evidence_sha256"),
            "occurred_at": self._time(occurred_at),
        })

    def active(self) -> list[dict[str, Any]]:
        _, incidents, _, _ = self._replay()
        return [dict(row) for row in incidents.values() if row["state"] not in {"CLOSED", "CLOSED_DISABLED"}]

    def strategy_enabled(self, strategy_sha256: str) -> bool:
        self._evidence(strategy_sha256, "strategy_sha256")
        _, incidents, _, _ = self._replay()
        for row in incidents.values():
            if row["strategy_sha256"] not in {"*", strategy_sha256}:
                continue
            if row["state"] not in {"CLOSED", "CLOSED_DISABLED"} or row["permanently_disabled"]:
                return False
        return True

    def require_strategy_enabled(self, strategy_sha256: str) -> None:
        if not self.strategy_enabled(strategy_sha256):
            raise IncidentLifecycleError("strategy has an unresolved incident or permanent disablement")

    def monetary_invariant_register(self) -> list[dict[str, Any]]:
        """Return the audited unresolved accounting incidents for release gating."""
        _, incidents, _, _ = self._replay()
        return [
            {"incident_id": row["incident_id"], "invariant": row["summary"], "resolved": False}
            for row in incidents.values()
            if row["category"] == "ACCOUNTING" and row["state"] != "CLOSED"
        ]

    def events(self) -> list[dict[str, Any]]:
        return self._replay()[0]
