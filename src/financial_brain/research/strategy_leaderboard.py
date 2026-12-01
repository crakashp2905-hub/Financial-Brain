"""Auditable research-candidate lifecycle counts, distinct from trading results."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GENESIS = "0" * 64
STATES = ("PROPOSED", "REJECTED_WITHOUT_TRIAL", "TRAINED", "INCONCLUSIVE",
          "PROVISIONALLY_POSITIVE", "FAILED")


class LeaderboardError(ValueError):
    """Invalid lifecycle transition or corrupt research leaderboard."""


def _sha(value: str, label: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(c not in "0123456789abcdef" for c in value)):
        raise LeaderboardError(f"{label} must be lowercase SHA-256")


def _utc(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise LeaderboardError("lifecycle timestamp must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class CandidateStatus:
    candidate_sha256: str
    family_id: str
    state: str
    state_event_sha256: str
    reason: str | None = None


class ResearchLeaderboard:
    """Local append-only, hash-chained lifecycle ledger with a current-state projection."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.execute("""CREATE TABLE IF NOT EXISTS candidate_events (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT UNIQUE NOT NULL,
            candidate_sha256 TEXT NOT NULL,
            event_type TEXT NOT NULL,
            body_json TEXT NOT NULL,
            previous_hash TEXT NOT NULL,
            event_hash TEXT NOT NULL UNIQUE)""")

    def close(self) -> None:
        self._con.close()

    def __enter__(self) -> ResearchLeaderboard:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _append(self, candidate_sha256: str, event_type: str, body: dict[str, Any]) -> str:
        row = self._con.execute("SELECT event_hash FROM candidate_events ORDER BY sequence DESC LIMIT 1").fetchone()
        previous = row[0] if row else GENESIS
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256((previous + candidate_sha256 + event_type + canonical).encode()).hexdigest()
        try:
            self._con.execute("INSERT INTO candidate_events(event_id,candidate_sha256,event_type,body_json,"
                              "previous_hash,event_hash) VALUES(?,?,?,?,?,?)",
                              (f"{event_type}:{candidate_sha256}:{digest[:16]}", candidate_sha256,
                               event_type, canonical, previous, digest))
        except sqlite3.IntegrityError as exc:
            raise LeaderboardError("duplicate lifecycle event") from exc
        return digest

    def _latest(self, candidate_sha256: str) -> tuple[str, dict[str, Any], str] | None:
        row = self._con.execute("SELECT event_type,body_json,event_hash FROM candidate_events "
                                "WHERE candidate_sha256=? ORDER BY sequence DESC LIMIT 1",
                                (candidate_sha256,)).fetchone()
        return None if row is None else (row[0], json.loads(row[1]), row[2])

    def propose(self, *, candidate_sha256: str, family_id: str, source_sha256: str,
                proposed_at: datetime) -> str:
        _sha(candidate_sha256, "candidate identity")
        _sha(source_sha256, "candidate source")
        if not isinstance(family_id, str) or not family_id.strip():
            raise LeaderboardError("family ID is required")
        if self._latest(candidate_sha256) is not None:
            raise LeaderboardError("candidate identity has already been proposed")
        return self._append(candidate_sha256, "PROPOSED", {
            "candidate_sha256": candidate_sha256, "family_id": family_id,
            "source_sha256": source_sha256, "proposed_at_utc": _utc(proposed_at),
        })

    def reject_without_trial(self, *, candidate_sha256: str, reason: str,
                             evidence_sha256: str, rejected_at: datetime) -> str:
        _sha(evidence_sha256, "rejection evidence")
        latest = self._latest(candidate_sha256)
        if latest is None or latest[0] != "PROPOSED":
            raise LeaderboardError("only an unstarted proposed candidate may be rejected without trial")
        if not isinstance(reason, str) or not reason.strip():
            raise LeaderboardError("rejection reason is required")
        body = {**latest[1], "reason": reason, "evidence_sha256": evidence_sha256,
                "rejected_at_utc": _utc(rejected_at)}
        return self._append(candidate_sha256, "REJECTED_WITHOUT_TRIAL", body)

    def mark_trained(self, *, candidate_sha256: str, artifact_sha256: str,
                     trained_at: datetime) -> str:
        _sha(artifact_sha256, "training artifact")
        latest = self._latest(candidate_sha256)
        if latest is None or latest[0] != "PROPOSED":
            raise LeaderboardError("training requires a currently proposed candidate")
        return self._append(candidate_sha256, "TRAINED", {
            **latest[1], "training_artifact_sha256": artifact_sha256,
            "trained_at_utc": _utc(trained_at),
        })

    def record_outcome(self, *, candidate_sha256: str, disposition: str,
                       result_sha256: str, recorded_at: datetime) -> str:
        _sha(result_sha256, "result")
        if disposition not in {"INCONCLUSIVE", "PROVISIONALLY_POSITIVE", "FAILED"}:
            raise LeaderboardError("outcome must be inconclusive, provisionally positive, or failed")
        latest = self._latest(candidate_sha256)
        if latest is None or latest[0] != "TRAINED":
            raise LeaderboardError("outcome requires a trained candidate")
        if disposition == "PROVISIONALLY_POSITIVE":
            return self._append(candidate_sha256, disposition, {
                **latest[1], "result_sha256": result_sha256, "recorded_at_utc": _utc(recorded_at),
                "promotion": "NOT_GRANTED_REQUIRES_INDEPENDENT_REVIEW",
            })
        return self._append(candidate_sha256, disposition, {
            **latest[1], "result_sha256": result_sha256, "recorded_at_utc": _utc(recorded_at),
        })

    def candidates(self) -> list[CandidateStatus]:
        ids = [row[0] for row in self._con.execute(
            "SELECT DISTINCT candidate_sha256 FROM candidate_events ORDER BY candidate_sha256")]
        output = []
        for candidate_id in ids:
            event_type, body, digest = self._latest(candidate_id)  # type: ignore[misc]
            output.append(CandidateStatus(candidate_id, body["family_id"], event_type, digest,
                                          body.get("reason")))
        return output

    def report(self, *, generated_at: datetime) -> dict[str, Any]:
        states = self.candidates()
        counts = {state: sum(row.state == state for row in states) for state in STATES}
        return {
            "schema": "fb.research_candidate_leaderboard.v1",
            "generated_at_utc": _utc(generated_at),
            "candidate_count": len(states), "counts": counts,
            "candidates": [{"candidate_sha256": row.candidate_sha256, "family_id": row.family_id,
                            "state": row.state, "state_event_sha256": row.state_event_sha256,
                            "reason": row.reason} for row in states],
            "interpretation": {
                "provisionally_positive": "not a promotion or profitability certification",
                "counts_are": "candidate lifecycle states, not strategy-performance evidence",
                "storage": "local hash-chained ledger; no independent timestamp custody",
            },
        }

    def audit(self) -> bool:
        previous = GENESIS
        rows = self._con.execute("SELECT candidate_sha256,event_type,body_json,previous_hash,event_hash "
                                 "FROM candidate_events ORDER BY sequence").fetchall()
        for candidate_id, event_type, body, stored_previous, stored_hash in rows:
            expected = hashlib.sha256((previous + candidate_id + event_type + body).encode()).hexdigest()
            if stored_previous != previous or stored_hash != expected:
                return False
            previous = expected
        return True


__all__ = ["CandidateStatus", "LeaderboardError", "ResearchLeaderboard", "STATES"]
