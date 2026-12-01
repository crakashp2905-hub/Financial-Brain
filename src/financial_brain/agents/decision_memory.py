"""Append-only, pre-outcome memory of each agent's versioned research belief."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GENESIS = "0" * 64
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class DecisionMemoryError(ValueError):
    """Invalid, post-outcome, conflicting, or corrupted agent memory."""


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def _timestamp(value: datetime | str, label: str) -> datetime:
    if isinstance(value, datetime):
        stamp = value
    elif isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise DecisionMemoryError(f"{label} must be an ISO timestamp") from exc
    else:
        raise DecisionMemoryError(f"{label} must be a timezone-aware ISO timestamp")
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise DecisionMemoryError(f"{label} must include a timezone")
    return stamp.astimezone(timezone.utc)


def _validate_sha(value: str, label: str) -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise DecisionMemoryError(f"{label} must be lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class AgentBelief:
    memory_id: str
    agent_id: str
    model_id: str
    model_version: str
    model_checkpoint_sha256: str
    hypothesis_id: str
    input_sha256: str
    known_as_of_utc: datetime | str
    recorded_at_utc: datetime | str
    belief: dict[str, object]
    uncertainty: dict[str, object]
    contradictions: tuple[str, ...]
    supersedes_memory_id: str | None = None
    # These fields exist solely to fail closed if a caller tries to write outcome-aware memory.
    outcome_id: str | None = None
    observed_outcome_ids: tuple[str, ...] = ()

    def body(self) -> dict[str, object]:
        for name in ("memory_id", "agent_id", "model_id", "model_version", "hypothesis_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise DecisionMemoryError(f"{name} is required")
        _validate_sha(self.model_checkpoint_sha256, "model_checkpoint_sha256")
        _validate_sha(self.input_sha256, "input_sha256")
        known = _timestamp(self.known_as_of_utc, "known_as_of_utc")
        recorded = _timestamp(self.recorded_at_utc, "recorded_at_utc")
        if known > recorded:
            raise DecisionMemoryError("known-as-of time cannot postdate the recorded belief")
        if self.outcome_id is not None or self.observed_outcome_ids:
            raise DecisionMemoryError("pre-outcome belief memory cannot contain outcome identifiers")
        if not isinstance(self.belief, dict) or not self.belief:
            raise DecisionMemoryError("an explicit nonempty belief object is required")
        if not isinstance(self.uncertainty, dict) or not self.uncertainty:
            raise DecisionMemoryError("an explicit nonempty uncertainty object is required")
        if not isinstance(self.contradictions, tuple) or any(
                not isinstance(value, str) or not value.strip() for value in self.contradictions):
            raise DecisionMemoryError("contradictions must be explicit string references")
        if self.supersedes_memory_id is not None and (
                not isinstance(self.supersedes_memory_id, str) or not self.supersedes_memory_id.strip()):
            raise DecisionMemoryError("supersedes_memory_id must be a nonempty correction reference")
        result: dict[str, object] = {
            "schema": "fb.agent-pre-outcome-belief.v1", "memory_id": self.memory_id,
            "agent_id": self.agent_id, "model_id": self.model_id,
            "model_version": self.model_version,
            "model_checkpoint_sha256": self.model_checkpoint_sha256,
            "hypothesis_id": self.hypothesis_id, "input_sha256": self.input_sha256,
            "known_as_of_utc": known.isoformat(), "recorded_at_utc": recorded.isoformat(),
            "belief": self.belief, "uncertainty": self.uncertainty,
            "contradictions": list(self.contradictions),
            "supersedes_memory_id": self.supersedes_memory_id,
            "outcome_visibility": "PRE_OUTCOME",
        }
        try:
            _canonical(result)
        except (TypeError, ValueError) as exc:
            raise DecisionMemoryError("belief memory must be finite canonical JSON") from exc
        return result


class AgentDecisionMemory:
    """Durable immutable belief journal; corrections append and preserve old records."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=10000")
        con.executescript("""
            CREATE TABLE IF NOT EXISTS agent_decision_memory_events (
                sequence INTEGER PRIMARY KEY,
                memory_id TEXT NOT NULL UNIQUE,
                event_sha256 TEXT NOT NULL UNIQUE,
                previous_sha256 TEXT NOT NULL,
                event_json TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS agent_memory_no_update
            BEFORE UPDATE ON agent_decision_memory_events
            BEGIN SELECT RAISE(ABORT, 'agent decision memory is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS agent_memory_no_delete
            BEFORE DELETE ON agent_decision_memory_events
            BEGIN SELECT RAISE(ABORT, 'agent decision memory is append-only'); END;
        """)
        return con

    def record(self, belief: AgentBelief) -> dict[str, object]:
        body = belief.body()
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            rows = [json.loads(row[0]) for row in con.execute(
                "SELECT event_json FROM agent_decision_memory_events ORDER BY sequence")]
            existing = {str(row.get("payload", {}).get("memory_id")): row.get("payload", {})
                        for row in rows}
            prior = existing.get(belief.memory_id)
            if prior is not None:
                if prior == body:
                    con.execute("COMMIT")
                    event = next(row for row in rows
                                 if row.get("payload", {}).get("memory_id") == belief.memory_id)
                    return {"created": False, **event}
                raise DecisionMemoryError("memory ID already exists with different immutable content")
            if belief.supersedes_memory_id is not None:
                original = existing.get(belief.supersedes_memory_id)
                if original is None:
                    raise DecisionMemoryError("correction must reference an existing preserved belief")
                for key in ("agent_id", "model_id", "hypothesis_id"):
                    if original.get(key) != body.get(key):
                        raise DecisionMemoryError("correction must preserve agent, model, and hypothesis identity")
            previous = con.execute(
                "SELECT sequence,event_sha256 FROM agent_decision_memory_events "
                "ORDER BY sequence DESC LIMIT 1").fetchone()
            sequence = 0 if previous is None else int(previous["sequence"]) + 1
            previous_hash = GENESIS if previous is None else str(previous["event_sha256"])
            event_body = {"schema": "fb.agent-decision-memory-event.v1", "sequence": sequence,
                          "previous_sha256": previous_hash, "payload": body}
            digest = hashlib.sha256(_canonical(event_body).encode("utf-8")).hexdigest()
            event = {**event_body, "event_sha256": digest}
            con.execute("INSERT INTO agent_decision_memory_events VALUES(?,?,?,?,?)",
                        (sequence, belief.memory_id, digest, previous_hash, _canonical(event)))
            con.execute("COMMIT")
            return {"created": True, **event}
        except Exception:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    def verify(self) -> bool:
        con = self._connect()
        try:
            previous = GENESIS
            seen: dict[str, dict[str, object]] = {}
            for expected, row in enumerate(con.execute(
                    "SELECT sequence,memory_id,event_sha256,previous_sha256,event_json "
                    "FROM agent_decision_memory_events ORDER BY sequence")):
                event = json.loads(row["event_json"])
                payload = event.get("payload")
                if not isinstance(payload, dict):
                    return False
                digest_body = {key: value for key, value in event.items() if key != "event_sha256"}
                digest = hashlib.sha256(_canonical(digest_body).encode("utf-8")).hexdigest()
                memory_id = payload.get("memory_id")
                if (row["sequence"] != expected or event.get("sequence") != expected
                        or row["memory_id"] != memory_id or event.get("schema") != "fb.agent-decision-memory-event.v1"
                        or event.get("previous_sha256") != previous or row["previous_sha256"] != previous
                        or event.get("event_sha256") != digest or row["event_sha256"] != digest
                        or payload.get("outcome_visibility") != "PRE_OUTCOME"
                        or memory_id in seen):
                    return False
                parent_id = payload.get("supersedes_memory_id")
                if parent_id is not None:
                    parent = seen.get(str(parent_id))
                    if parent is None or any(parent.get(key) != payload.get(key)
                                             for key in ("agent_id", "model_id", "hypothesis_id")):
                        return False
                if not isinstance(memory_id, str):
                    return False
                seen[memory_id] = payload
                previous = digest
            return True
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            return False
        finally:
            con.close()

    def records(self, *, agent_id: str | None = None,
                hypothesis_id: str | None = None) -> tuple[dict[str, object], ...]:
        if agent_id is not None and (not isinstance(agent_id, str) or not agent_id.strip()):
            raise DecisionMemoryError("agent_id filter must be nonempty")
        if hypothesis_id is not None and (not isinstance(hypothesis_id, str) or not hypothesis_id.strip()):
            raise DecisionMemoryError("hypothesis_id filter must be nonempty")
        con = self._connect()
        try:
            result = []
            for row in con.execute("SELECT event_json FROM agent_decision_memory_events ORDER BY sequence"):
                event = json.loads(row[0])
                payload = event.get("payload", {})
                if agent_id is not None and payload.get("agent_id") != agent_id:
                    continue
                if hypothesis_id is not None and payload.get("hypothesis_id") != hypothesis_id:
                    continue
                result.append(event)
            return tuple(result)
        finally:
            con.close()
