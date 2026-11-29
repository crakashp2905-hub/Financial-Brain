"""Durable per-session pins for deployed policy artifacts and behavior definitions."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class PolicyFreezeError(ValueError):
    """A policy snapshot is invalid or differs from the session's frozen identity."""


def _stamp(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise PolicyFreezeError("session start must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _valid_sha(value: str, name: str) -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise PolicyFreezeError(f"{name} must be a lowercase SHA-256")


def _canonical(value: dict[str, str]) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True, slots=True)
class PolicySessionFreeze:
    session_id: str
    policy_id: str
    artifact_sha256: str
    state_definition_sha256: str
    reward_definition_sha256: str
    started_at_utc: datetime

    def __post_init__(self) -> None:
        for name in ("session_id", "policy_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or value.strip() != value:
                raise PolicyFreezeError(f"{name} is required")
        for name in ("artifact_sha256", "state_definition_sha256", "reward_definition_sha256"):
            _valid_sha(getattr(self, name), name)
        _stamp(self.started_at_utc)

    def body(self) -> dict[str, str]:
        value = asdict(self)
        value["started_at_utc"] = _stamp(self.started_at_utc)
        return value

    @property
    def sha256(self) -> str:
        return hashlib.sha256(_canonical(self.body()).encode("utf-8")).hexdigest()


class PolicyFreezeStore:
    """Append-only session snapshots. Call `assert_unchanged` before each policy evaluation."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(self.path))
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.execute("""CREATE TABLE IF NOT EXISTS policy_session_freezes (
            session_id TEXT PRIMARY KEY, policy_id TEXT NOT NULL, artifact_sha256 TEXT NOT NULL,
            state_definition_sha256 TEXT NOT NULL, reward_definition_sha256 TEXT NOT NULL,
            started_at_utc TEXT NOT NULL, snapshot_sha256 TEXT NOT NULL)""")
        self._con.execute("""CREATE TRIGGER IF NOT EXISTS policy_freezes_no_update
            BEFORE UPDATE ON policy_session_freezes BEGIN SELECT RAISE(ABORT,'policy freeze is immutable'); END""")
        self._con.execute("""CREATE TRIGGER IF NOT EXISTS policy_freezes_no_delete
            BEFORE DELETE ON policy_session_freezes BEGIN SELECT RAISE(ABORT,'policy freeze is immutable'); END""")
        self._con.commit()

    def close(self) -> None:
        self._con.close()

    def freeze(self, snapshot: PolicySessionFreeze) -> bool:
        if not isinstance(snapshot, PolicySessionFreeze):
            raise PolicyFreezeError("typed PolicySessionFreeze is required")
        body = snapshot.body()
        self._con.execute("BEGIN IMMEDIATE")
        try:
            row = self._con.execute(
                "SELECT policy_id,artifact_sha256,state_definition_sha256,reward_definition_sha256,"
                "started_at_utc,snapshot_sha256 FROM policy_session_freezes WHERE session_id=?",
                [snapshot.session_id],
            ).fetchone()
            expected = (snapshot.policy_id, snapshot.artifact_sha256,
                        snapshot.state_definition_sha256, snapshot.reward_definition_sha256,
                        body["started_at_utc"], snapshot.sha256)
            if row is not None:
                if row != expected:
                    raise PolicyFreezeError("session already has a conflicting frozen policy identity")
                self._con.rollback()
                return False
            self._con.execute("INSERT INTO policy_session_freezes VALUES (?,?,?,?,?,?,?)",
                              (snapshot.session_id, *expected))
            self._con.commit()
            return True
        except BaseException:
            self._con.rollback()
            raise

    def assert_unchanged(self, session_id: str, *, policy_id: str, artifact_sha256: str,
                         state_definition_sha256: str, reward_definition_sha256: str) -> None:
        row = self._con.execute(
            "SELECT policy_id,artifact_sha256,state_definition_sha256,reward_definition_sha256 "
            "FROM policy_session_freezes WHERE session_id=?", [session_id],
        ).fetchone()
        current = (policy_id, artifact_sha256, state_definition_sha256, reward_definition_sha256)
        if row is None:
            raise PolicyFreezeError("session has no frozen policy identity")
        if row != current:
            raise PolicyFreezeError("policy weights, state definition, or reward changed during session")

    def verify(self) -> bool:
        rows = self._con.execute(
            "SELECT session_id,policy_id,artifact_sha256,state_definition_sha256,reward_definition_sha256,"
            "started_at_utc,snapshot_sha256 FROM policy_session_freezes ORDER BY session_id"
        ).fetchall()
        for session_id, policy_id, artifact, state, reward, started, digest in rows:
            values = (artifact, state, reward)
            if any(not isinstance(value, str) or not _SHA256.fullmatch(value) for value in values):
                return False
            try:
                at = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
                snapshot = PolicySessionFreeze(str(session_id), str(policy_id), str(artifact),
                                               str(state), str(reward), at)
            except (ValueError, TypeError):
                return False
            if snapshot.sha256 != digest:
                return False
        return True
