"""Append-only, content-addressed evidence lineage for agent research decisions.

This graph records references to evidence; it does not authenticate the referenced source or
confer promotion authority. All decisions remain research-only unless another explicit gate
grants a separately scoped paper permission.
"""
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
NODE_TYPES = frozenset({"HYPOTHESIS", "INPUT", "MODEL", "BACKTEST", "CRITIQUE", "OUTCOME",
                        "PROMOTION_DECISION"})
ALLOWED_EDGES = frozenset({
    ("HYPOTHESIS", "INPUT"), ("INPUT", "MODEL"), ("MODEL", "BACKTEST"),
    ("BACKTEST", "CRITIQUE"), ("CRITIQUE", "OUTCOME"), ("BACKTEST", "OUTCOME"),
    ("OUTCOME", "PROMOTION_DECISION"), ("CRITIQUE", "PROMOTION_DECISION"),
    ("HYPOTHESIS", "MODEL"),
})


class EvidenceGraphError(ValueError):
    """The evidence lineage is malformed, temporally invalid, or corrupted."""


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def _digest(value: str) -> bool:
    return isinstance(value, str) and bool(_SHA256.fullmatch(value))


def _timestamp(value: datetime | str, field: str) -> datetime:
    if isinstance(value, datetime):
        stamp = value
    elif isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise EvidenceGraphError(f"{field} must be an ISO timestamp") from exc
    else:
        raise EvidenceGraphError(f"{field} must be a timezone-aware ISO timestamp")
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise EvidenceGraphError(f"{field} must include a timezone")
    return stamp.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class EvidenceNode:
    node_id: str
    node_type: str
    hypothesis_id: str
    artifact_sha256: str
    recorded_at_utc: datetime | str
    known_as_of_utc: datetime | str
    actor_id: str
    uncertainty: dict[str, object]
    contradictions: tuple[str, ...] = ()
    supersedes_node_id: str | None = None

    def body(self) -> dict[str, object]:
        if not isinstance(self.node_id, str) or not self.node_id.strip():
            raise EvidenceGraphError("node_id is required")
        if self.node_type not in NODE_TYPES:
            raise EvidenceGraphError("unsupported evidence node type")
        if not isinstance(self.hypothesis_id, str) or not self.hypothesis_id.strip():
            raise EvidenceGraphError("hypothesis_id is required")
        if not _digest(self.artifact_sha256):
            raise EvidenceGraphError("artifact_sha256 must be lowercase SHA-256")
        if not isinstance(self.actor_id, str) or not self.actor_id.strip():
            raise EvidenceGraphError("actor_id is required")
        recorded = _timestamp(self.recorded_at_utc, "recorded_at_utc")
        available = _timestamp(self.known_as_of_utc, "known_as_of_utc")
        if available > recorded:
            raise EvidenceGraphError("known-as-of time cannot postdate the recorded decision")
        if not isinstance(self.uncertainty, dict):
            raise EvidenceGraphError("uncertainty must be an explicit JSON object")
        if not isinstance(self.contradictions, tuple) or any(
                not isinstance(item, str) or not item.strip() for item in self.contradictions):
            raise EvidenceGraphError("contradictions must be a tuple of explicit references")
        if self.node_type == "PROMOTION_DECISION":
            if self.uncertainty.get("promotion_authority", False) is not False:
                raise EvidenceGraphError("evidence graph decisions cannot claim promotion authority")
        if self.supersedes_node_id is not None and (
                not isinstance(self.supersedes_node_id, str) or not self.supersedes_node_id.strip()):
            raise EvidenceGraphError("supersedes_node_id must be a nonempty correction reference")
        result: dict[str, object] = {
            "schema": "fb.agent-evidence-node.v1", "node_id": self.node_id,
            "node_type": self.node_type, "hypothesis_id": self.hypothesis_id,
            "artifact_sha256": self.artifact_sha256,
            "recorded_at_utc": recorded.isoformat(), "known_as_of_utc": available.isoformat(),
            "actor_id": self.actor_id, "uncertainty": self.uncertainty,
            "contradictions": list(self.contradictions), "supersedes_node_id": self.supersedes_node_id,
        }
        try:
            _canonical(result)
        except (TypeError, ValueError) as exc:
            raise EvidenceGraphError("node evidence must be finite canonical JSON") from exc
        return result


class AgentEvidenceGraph:
    """SQLite append-only event log for explicit hypothesis-to-decision provenance."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=10000")
        con.executescript("""
            CREATE TABLE IF NOT EXISTS agent_evidence_events (
                sequence INTEGER PRIMARY KEY,
                event_type TEXT NOT NULL,
                event_sha256 TEXT NOT NULL UNIQUE,
                previous_sha256 TEXT NOT NULL,
                event_json TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS agent_evidence_no_update
            BEFORE UPDATE ON agent_evidence_events
            BEGIN SELECT RAISE(ABORT, 'agent evidence graph is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS agent_evidence_no_delete
            BEFORE DELETE ON agent_evidence_events
            BEGIN SELECT RAISE(ABORT, 'agent evidence graph is append-only'); END;
        """)
        return con

    def append_node(self, node: EvidenceNode) -> dict[str, object]:
        body = node.body()
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            records = [json.loads(row[0]) for row in con.execute(
                "SELECT event_json FROM agent_evidence_events ORDER BY sequence")]
            known: dict[str, dict[str, object]] = {}
            for event in records:
                if event.get("event_type") == "NODE":
                    payload = event.get("payload")
                    if isinstance(payload, dict):
                        known[str(payload.get("node_id"))] = payload
            if node.node_id in known:
                if known[node.node_id] == body:
                    con.execute("COMMIT")
                    prior = next(event for event in records
                                 if event.get("event_type") == "NODE"
                                 and event.get("payload", {}).get("node_id") == node.node_id)
                    return {"created": False, **prior}
                raise EvidenceGraphError("node ID already exists with different immutable content")
            if node.supersedes_node_id is not None:
                original = known.get(node.supersedes_node_id)
                if original is None or original.get("hypothesis_id") != node.hypothesis_id:
                    raise EvidenceGraphError("correction must reference an existing node for this hypothesis")
                if original.get("node_type") != node.node_type:
                    raise EvidenceGraphError("correction node type must match the preserved original")
            prior_nodes = [value for value in known.values()
                           if value.get("hypothesis_id") == node.hypothesis_id]
            if node.node_type == "HYPOTHESIS" and prior_nodes:
                raise EvidenceGraphError("hypothesis root already exists")
            if node.node_type != "HYPOTHESIS" and not any(
                    value.get("node_type") == "HYPOTHESIS" for value in prior_nodes):
                raise EvidenceGraphError("evidence cannot be attached before a hypothesis root")
            if node.node_type == "PROMOTION_DECISION" and not any(
                    value.get("node_type") == "OUTCOME" for value in prior_nodes):
                raise EvidenceGraphError("promotion decision requires an explicit outcome node")
            prior = con.execute(
                "SELECT sequence,event_sha256 FROM agent_evidence_events ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            sequence = 0 if prior is None else int(prior["sequence"]) + 1
            previous_hash = GENESIS if prior is None else str(prior["event_sha256"])
            event_body = {"schema": "fb.agent-evidence-event.v1", "event_type": "NODE",
                          "sequence": sequence, "previous_sha256": previous_hash, "payload": body}
            event_json = _canonical(event_body)
            event_hash = hashlib.sha256(event_json.encode("utf-8")).hexdigest()
            con.execute("INSERT INTO agent_evidence_events VALUES(?,?,?,?,?)",
                        (sequence, "NODE", event_hash, previous_hash,
                         _canonical({**event_body, "event_sha256": event_hash})))
            con.execute("COMMIT")
            return {"created": True, **body, "event_sha256": event_hash}
        except Exception:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    def append_edge(self, *, hypothesis_id: str, from_node_id: str,
                    to_node_id: str) -> dict[str, object]:
        if not all(isinstance(value, str) and value.strip()
                   for value in (hypothesis_id, from_node_id, to_node_id)):
            raise EvidenceGraphError("edge hypothesis and node IDs are required")
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            records = [json.loads(row[0]) for row in con.execute(
                "SELECT event_json FROM agent_evidence_events ORDER BY sequence")]
            nodes: dict[str, dict[str, object]] = {}
            edges: set[tuple[str, str]] = set()
            for event in records:
                payload = event.get("payload", {})
                if event.get("event_type") == "NODE":
                    nodes[str(payload.get("node_id"))] = payload
                elif event.get("event_type") == "EDGE":
                    edges.add((str(payload.get("from_node_id")), str(payload.get("to_node_id"))))
            source, target = nodes.get(from_node_id), nodes.get(to_node_id)
            if source is None or target is None:
                raise EvidenceGraphError("edge endpoints must already exist")
            if source.get("hypothesis_id") != hypothesis_id or target.get("hypothesis_id") != hypothesis_id:
                raise EvidenceGraphError("edge endpoints must share the declared hypothesis")
            pair = (str(source.get("node_type")), str(target.get("node_type")))
            if pair not in ALLOWED_EDGES:
                raise EvidenceGraphError("edge violates the evidence lineage type contract")
            if (from_node_id, to_node_id) in edges:
                con.execute("COMMIT")
                return {"created": False, "from_node_id": from_node_id, "to_node_id": to_node_id}
            if _timestamp(str(source["known_as_of_utc"]), "source known-as-of") > \
                    _timestamp(str(target["recorded_at_utc"]), "target recorded-at"):
                raise EvidenceGraphError("source evidence was not known by the downstream decision time")
            # Check reachability before insertion to forbid cycles.
            pending = [to_node_id]
            visited: set[str] = set()
            while pending:
                current = pending.pop()
                if current == from_node_id:
                    raise EvidenceGraphError("evidence graph cannot contain cycles")
                if current not in visited:
                    visited.add(current)
                    pending.extend(right for left, right in edges if left == current)
            prior = con.execute(
                "SELECT sequence,event_sha256 FROM agent_evidence_events ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            sequence = 0 if prior is None else int(prior["sequence"]) + 1
            previous_hash = GENESIS if prior is None else str(prior["event_sha256"])
            payload = {"schema": "fb.agent-evidence-edge.v1", "hypothesis_id": hypothesis_id,
                       "from_node_id": from_node_id, "to_node_id": to_node_id}
            event_body = {"schema": "fb.agent-evidence-event.v1", "event_type": "EDGE",
                          "sequence": sequence, "previous_sha256": previous_hash, "payload": payload}
            event_json = _canonical(event_body)
            event_hash = hashlib.sha256(event_json.encode("utf-8")).hexdigest()
            con.execute("INSERT INTO agent_evidence_events VALUES(?,?,?,?,?)",
                        (sequence, "EDGE", event_hash, previous_hash,
                         _canonical({**event_body, "event_sha256": event_hash})))
            con.execute("COMMIT")
            return {"created": True, **payload, "event_sha256": event_hash}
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
            node_map: dict[str, dict[str, object]] = {}
            rows = con.execute("SELECT sequence,event_type,event_sha256,previous_sha256,event_json "
                               "FROM agent_evidence_events ORDER BY sequence")
            for expected, row in enumerate(rows):
                record = json.loads(row["event_json"])
                digest_body = {key: value for key, value in record.items() if key != "event_sha256"}
                digest = hashlib.sha256(_canonical(digest_body).encode("utf-8")).hexdigest()
                if (row["sequence"] != expected or record.get("sequence") != expected
                        or record.get("event_type") != row["event_type"]
                        or record.get("previous_sha256") != previous
                        or row["previous_sha256"] != previous
                        or record.get("event_sha256") != digest or row["event_sha256"] != digest):
                    return False
                if record.get("schema") != "fb.agent-evidence-event.v1":
                    return False
                if record.get("event_type") == "NODE":
                    payload = record.get("payload")
                    if not isinstance(payload, dict) or payload.get("schema") != "fb.agent-evidence-node.v1":
                        return False
                    node_id = payload.get("node_id")
                    if not isinstance(node_id, str) or node_id in node_map:
                        return False
                    node_map[node_id] = payload
                elif record.get("event_type") == "EDGE":
                    payload = record.get("payload")
                    if not isinstance(payload, dict) or payload.get("schema") != "fb.agent-evidence-edge.v1":
                        return False
                    from_id, to_id = payload.get("from_node_id"), payload.get("to_node_id")
                    if not isinstance(from_id, str) or not isinstance(to_id, str):
                        return False
                    source, target = node_map.get(from_id), node_map.get(to_id)
                    if source is None or target is None:
                        return False
                    pair = (str(source.get("node_type")), str(target.get("node_type")))
                    if pair not in ALLOWED_EDGES or source.get("hypothesis_id") != payload.get("hypothesis_id") \
                            or target.get("hypothesis_id") != payload.get("hypothesis_id"):
                        return False
                else:
                    return False
                previous = digest
            return True
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            return False
        finally:
            con.close()

    def events(self) -> list[dict[str, object]]:
        con = self._connect()
        try:
            return [json.loads(row[0]) for row in con.execute(
                "SELECT event_json FROM agent_evidence_events ORDER BY sequence")]
        finally:
            con.close()
