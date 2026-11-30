"""Append-only baseline registry and reviewer-pinned champion designation."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

_SHA = re.compile(r"^[0-9a-f]{64}$")
_ZERO = "0" * 64


class BaselineRegistryError(ValueError):
    """A baseline identity, champion decision, or journal invariant is invalid."""


def _digest(value: str, field: str) -> str:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise BaselineRegistryError(f"{field} must be a lowercase SHA-256 digest")
    return value


def _stamp(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise BaselineRegistryError("event timestamp must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


@dataclass(frozen=True, slots=True)
class BaselineSpec:
    baseline_id: str
    version: str
    policy_sha256: str
    artifact_sha256: str
    configuration_sha256: str
    simulator_sha256: str
    cost_schedule_sha256: str

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip() or value.strip() != value
               for value in (self.baseline_id, self.version)):
            raise BaselineRegistryError("baseline ID and version are required")
        for field in ("policy_sha256", "artifact_sha256", "configuration_sha256",
                      "simulator_sha256", "cost_schedule_sha256"):
            _digest(getattr(self, field), field)

    @property
    def identity_sha256(self) -> str:
        return hashlib.sha256(_canonical(asdict(self)).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class RegistryEvent:
    sequence: int
    event_id: str
    event_type: str
    baseline_id: str
    actor_id: str
    actor_type: str
    occurred_at_utc: str
    evidence_sha256: str
    approval_sha256: str | None
    prior_champion_id: str | None
    previous_event_sha256: str
    event_sha256: str


class BaselineRegistry:
    """SQLite registry whose definitions/events cannot be updated or deleted."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(self.path))
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.execute("PRAGMA foreign_keys=ON")
        self._con.execute("""CREATE TABLE IF NOT EXISTS baseline_specs (
            baseline_id TEXT PRIMARY KEY, identity_sha256 TEXT NOT NULL UNIQUE,
            spec_json TEXT NOT NULL, registration_event_sha256 TEXT NOT NULL)""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS baseline_registry_events (
            sequence INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL,
            event_type TEXT NOT NULL, baseline_id TEXT NOT NULL,
            actor_id TEXT NOT NULL, actor_type TEXT NOT NULL,
            occurred_at_utc TEXT NOT NULL, evidence_sha256 TEXT NOT NULL,
            approval_sha256 TEXT, prior_champion_id TEXT,
            previous_event_sha256 TEXT NOT NULL, event_sha256 TEXT NOT NULL,
            FOREIGN KEY(baseline_id) REFERENCES baseline_specs(baseline_id))""")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS baseline_specs_no_update BEFORE UPDATE ON baseline_specs BEGIN SELECT RAISE(ABORT,'baseline specs are immutable'); END")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS baseline_specs_no_delete BEFORE DELETE ON baseline_specs BEGIN SELECT RAISE(ABORT,'baseline specs are immutable'); END")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS baseline_registry_events_no_update BEFORE UPDATE ON baseline_registry_events BEGIN SELECT RAISE(ABORT,'baseline registry events are append-only'); END")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS baseline_registry_events_no_delete BEFORE DELETE ON baseline_registry_events BEGIN SELECT RAISE(ABORT,'baseline registry events are append-only'); END")
        self._con.commit()

    def close(self) -> None:
        self._con.close()

    def register(self, spec: BaselineSpec, *, event_id: str, actor_id: str,
                 actor_type: str, evidence_sha256: str, occurred_at: datetime) -> bool:
        """Register an immutable baseline definition; repeat only exact idempotent event."""
        if not isinstance(spec, BaselineSpec):
            raise BaselineRegistryError("typed BaselineSpec is required")
        if actor_type not in {"HUMAN_RESEARCHER", "HUMAN_REVIEWER"}:
            raise BaselineRegistryError("baseline registration requires a named human actor")
        self._validate_event_inputs(event_id, actor_id, evidence_sha256, occurred_at)
        existing = self._con.execute(
            "SELECT identity_sha256 FROM baseline_specs WHERE baseline_id=?", [spec.baseline_id]
        ).fetchone()
        if existing is not None:
            if existing[0] != spec.identity_sha256:
                raise BaselineRegistryError("registered baseline identity is immutable")
            prior = self._con.execute(
                "SELECT event_type,baseline_id,actor_id,actor_type,occurred_at_utc,evidence_sha256,"
                "approval_sha256,prior_champion_id FROM baseline_registry_events WHERE event_id=?",
                [event_id],
            ).fetchone()
            if prior == ("BASELINE_REGISTERED", spec.baseline_id, actor_id, actor_type,
                         _stamp(occurred_at), evidence_sha256, None, None):
                return False
            raise BaselineRegistryError("baseline already registered or event ID conflicts")
        self._con.execute("BEGIN IMMEDIATE")
        try:
            sequence, previous = self._next_link()
            body = self._event_body(
                sequence, event_id, "BASELINE_REGISTERED", spec.baseline_id,
                actor_id, actor_type, occurred_at, evidence_sha256, None, None, previous,
            )
            event_hash = hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()
            self._con.execute("INSERT INTO baseline_specs VALUES (?,?,?,?)", [
                spec.baseline_id, spec.identity_sha256, _canonical(asdict(spec)), event_hash,
            ])
            self._insert_event(body, event_hash)
            self._con.commit()
        except Exception:
            self._con.rollback()
            raise
        return True

    def pin_champion(self, baseline_id: str, *, event_id: str, actor_id: str,
                     approval_sha256: str, evidence_sha256: str,
                     occurred_at: datetime, replace_from: str | None = None) -> bool:
        """Pin or explicitly replace champion using human approval, never RL metrics."""
        if not isinstance(baseline_id, str) or not baseline_id.strip():
            raise BaselineRegistryError("champion baseline ID is required")
        _digest(approval_sha256, "approval_sha256")
        self._validate_event_inputs(event_id, actor_id, evidence_sha256, occurred_at)
        self._con.execute("BEGIN IMMEDIATE")
        try:
            prior_event = self._con.execute(
                "SELECT event_type,baseline_id,actor_id,actor_type,occurred_at_utc,evidence_sha256,"
                "approval_sha256,prior_champion_id FROM baseline_registry_events WHERE event_id=?",
                [event_id],
            ).fetchone()
            expected_type = "CHAMPION_PINNED" if replace_from is None else "CHAMPION_REPLACED"
            if prior_event is not None:
                if prior_event == (expected_type, baseline_id, actor_id, "HUMAN_REVIEWER",
                                   _stamp(occurred_at), evidence_sha256, approval_sha256,
                                   replace_from):
                    self._con.rollback()
                    return False
                raise BaselineRegistryError("event ID is immutable and already conflicts")
            if self._con.execute(
                    "SELECT 1 FROM baseline_specs WHERE baseline_id=?", [baseline_id]
            ).fetchone() is None:
                raise BaselineRegistryError("champion must reference a registered baseline")
            current = self.current_champion()
            if current is None and replace_from is not None:
                raise BaselineRegistryError("cannot replace a champion when none is pinned")
            if current is not None and replace_from != current.baseline_id:
                raise BaselineRegistryError("champion replacement must name the exact current champion")
            event_type = "CHAMPION_PINNED" if current is None else "CHAMPION_REPLACED"
            prior_id = current.baseline_id if current is not None else None
            sequence, previous = self._next_link()
            body = self._event_body(
                sequence, event_id, event_type, baseline_id, actor_id, "HUMAN_REVIEWER",
                occurred_at, evidence_sha256, approval_sha256, prior_id, previous,
            )
            event_hash = hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()
            self._insert_event(body, event_hash)
            self._con.commit()
        except Exception:
            self._con.rollback()
            raise
        return True

    def current_champion(self) -> RegistryEvent | None:
        row = self._con.execute(
            "SELECT sequence,event_id,event_type,baseline_id,actor_id,actor_type,occurred_at_utc,"
            "evidence_sha256,approval_sha256,prior_champion_id,previous_event_sha256,event_sha256 "
            "FROM baseline_registry_events WHERE event_type IN ('CHAMPION_PINNED','CHAMPION_REPLACED') "
            "ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        return RegistryEvent(*row) if row else None

    def verify(self) -> bool:
        previous = _ZERO
        registered: dict[str, str] = {}
        champion_id: str | None = None
        rows = self._con.execute(
            "SELECT sequence,event_id,event_type,baseline_id,actor_id,actor_type,occurred_at_utc,"
            "evidence_sha256,approval_sha256,prior_champion_id,previous_event_sha256,event_sha256 "
            "FROM baseline_registry_events ORDER BY sequence"
        ).fetchall()
        for expected_sequence, row in enumerate(rows, start=1):
            event = RegistryEvent(*row)
            if event.sequence != expected_sequence or event.previous_event_sha256 != previous:
                return False
            body = self._event_body(
                event.sequence, event.event_id, event.event_type, event.baseline_id,
                event.actor_id, event.actor_type,
                datetime.fromisoformat(event.occurred_at_utc.replace("Z", "+00:00")),
                event.evidence_sha256, event.approval_sha256, event.prior_champion_id,
                event.previous_event_sha256,
            )
            expected_hash = hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()
            if expected_hash != event.event_sha256:
                return False
            if event.event_type == "BASELINE_REGISTERED":
                if event.baseline_id in registered or event.actor_type not in {
                        "HUMAN_RESEARCHER", "HUMAN_REVIEWER"}:
                    return False
                spec = self._con.execute(
                    "SELECT identity_sha256,spec_json,registration_event_sha256 FROM baseline_specs "
                    "WHERE baseline_id=?", [event.baseline_id]
                ).fetchone()
                if spec is None:
                    return False
                try:
                    spec_body = json.loads(spec[1])
                except (TypeError, json.JSONDecodeError):
                    return False
                if (hashlib.sha256(_canonical(spec_body).encode("utf-8")).hexdigest() != spec[0]
                        or spec[2] != event.event_sha256):
                    return False
                registered[event.baseline_id] = spec[0]
            elif event.event_type == "CHAMPION_PINNED":
                if (champion_id is not None or event.prior_champion_id is not None
                        or event.baseline_id not in registered or event.actor_type != "HUMAN_REVIEWER"
                        or event.approval_sha256 is None):
                    return False
                champion_id = event.baseline_id
            elif event.event_type == "CHAMPION_REPLACED":
                if (champion_id is None or event.prior_champion_id != champion_id
                        or event.baseline_id not in registered or event.actor_type != "HUMAN_REVIEWER"
                        or event.approval_sha256 is None):
                    return False
                champion_id = event.baseline_id
            else:
                return False
            previous = event.event_sha256
        if self._con.execute("SELECT COUNT(*) FROM baseline_specs").fetchone()[0] != len(registered):
            return False
        return True

    def _next_link(self) -> tuple[int, str]:
        row = self._con.execute(
            "SELECT sequence,event_sha256 FROM baseline_registry_events ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        return (1, _ZERO) if row is None else (row[0] + 1, row[1])

    @staticmethod
    def _event_body(sequence: int, event_id: str, event_type: str, baseline_id: str,
                    actor_id: str, actor_type: str, occurred_at: datetime,
                    evidence_sha256: str, approval_sha256: str | None,
                    prior_champion_id: str | None, previous_event_sha256: str) -> dict[str, object]:
        return {
            "sequence": sequence, "event_id": event_id, "event_type": event_type,
            "baseline_id": baseline_id, "actor_id": actor_id, "actor_type": actor_type,
            "occurred_at_utc": _stamp(occurred_at), "evidence_sha256": evidence_sha256,
            "approval_sha256": approval_sha256, "prior_champion_id": prior_champion_id,
            "previous_event_sha256": previous_event_sha256,
        }

    def _insert_event(self, body: dict[str, object], event_hash: str) -> None:
        self._con.execute(
            "INSERT INTO baseline_registry_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            [body["sequence"], body["event_id"], body["event_type"], body["baseline_id"],
             body["actor_id"], body["actor_type"], body["occurred_at_utc"],
             body["evidence_sha256"], body["approval_sha256"], body["prior_champion_id"],
             body["previous_event_sha256"], event_hash],
        )

    @staticmethod
    def _validate_event_inputs(event_id: str, actor_id: str, evidence_sha256: str,
                               occurred_at: datetime) -> None:
        if any(not isinstance(value, str) or not value.strip()
               for value in (event_id, actor_id)):
            raise BaselineRegistryError("event and actor IDs are required")
        _digest(evidence_sha256, "evidence_sha256")
        _stamp(occurred_at)


__all__ = ["BaselineRegistry", "BaselineRegistryError", "BaselineSpec", "RegistryEvent"]
