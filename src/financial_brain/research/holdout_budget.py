"""Predeclared candidate-by-period holdout exposure budgets with keyed seals."""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GENESIS = "0" * 64


class HoldoutBudgetError(PermissionError):
    """Holdout budget is invalid, exhausted, altered, or already viewed by this candidate."""


def _sha(value: str, label: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(c not in "0123456789abcdef" for c in value)):
        raise HoldoutBudgetError(f"{label} must be lowercase SHA-256")


def _utc(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise HoldoutBudgetError("timestamp must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat()


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True, slots=True)
class HoldoutBudget:
    holdout_id: str
    dataset_manifest_sha256: str
    period_manifest_sha256: str
    max_candidate_views: int
    observations_per_view: int
    max_observations: int
    expires_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.holdout_id, str) or not self.holdout_id.strip():
            raise HoldoutBudgetError("holdout ID is required")
        _sha(self.dataset_manifest_sha256, "dataset manifest")
        _sha(self.period_manifest_sha256, "period manifest")
        for name in ("max_candidate_views", "observations_per_view", "max_observations"):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise HoldoutBudgetError(f"{name} must be a positive integer")
        if self.max_candidate_views * self.observations_per_view > self.max_observations:
            raise HoldoutBudgetError("observation budget cannot cover the declared candidate-view budget")
        _utc(self.expires_at)

    def body(self) -> dict[str, Any]:
        return {"schema": "fb.protected_holdout_budget.v1", "holdout_id": self.holdout_id,
                "dataset_manifest_sha256": self.dataset_manifest_sha256,
                "period_manifest_sha256": self.period_manifest_sha256,
                "max_candidate_views": self.max_candidate_views,
                "observations_per_view": self.observations_per_view,
                "max_observations": self.max_observations,
                "expires_at_utc": _utc(self.expires_at)}


class HoldoutExposureLedger:
    """Local SQLite ledger requiring a keyed budget seal before any candidate view."""

    def __init__(self, path: Path | str, *, signing_key: bytes) -> None:
        if not isinstance(signing_key, bytes) or len(signing_key) < 32:
            raise HoldoutBudgetError("external HMAC signing key must contain at least 32 bytes")
        self._key = signing_key
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.execute("""CREATE TABLE IF NOT EXISTS holdout_events (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT UNIQUE NOT NULL,
            holdout_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            body_json TEXT NOT NULL,
            previous_hash TEXT NOT NULL,
            event_hash TEXT NOT NULL UNIQUE)""")

    def close(self) -> None:
        self._con.close()

    def __enter__(self) -> HoldoutExposureLedger:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _append(self, holdout_id: str, event_type: str, body: dict[str, Any]) -> str:
        row = self._con.execute("SELECT event_hash FROM holdout_events ORDER BY sequence DESC LIMIT 1").fetchone()
        previous = row[0] if row else GENESIS
        canonical = _canonical(body)
        digest = hmac.new(self._key, (previous + holdout_id + event_type + canonical).encode(),
                          hashlib.sha256).hexdigest()
        self._con.execute("INSERT INTO holdout_events(event_id,holdout_id,event_type,body_json,previous_hash,event_hash)"
                          " VALUES(?,?,?,?,?,?)",
                          (f"{event_type}:{holdout_id}:{digest[:16]}", holdout_id, event_type,
                           canonical, previous, digest))
        return digest

    def _events(self, holdout_id: str) -> list[tuple[str, dict[str, Any], str]]:
        rows = self._con.execute("SELECT event_type,body_json,event_hash FROM holdout_events "
                                 "WHERE holdout_id=? ORDER BY sequence", (holdout_id,)).fetchall()
        return [(kind, json.loads(body), digest) for kind, body, digest in rows]

    def seal_budget(self, budget: HoldoutBudget, *, declared_at: datetime) -> str:
        if not isinstance(budget, HoldoutBudget):
            raise HoldoutBudgetError("a typed holdout budget is required")
        if _utc(declared_at) >= _utc(budget.expires_at):
            raise HoldoutBudgetError("budget must be sealed before its expiry")
        if self._events(budget.holdout_id):
            raise HoldoutBudgetError("holdout budget already exists and is immutable")
        body = {"budget": budget.body(), "declared_at_utc": _utc(declared_at)}
        return self._append(budget.holdout_id, "BUDGET_SEALED", body)

    def authorize_view(self, *, holdout_id: str, candidate_sha256: str,
                       candidate_source_sha256: str, observations: int,
                       decision_at: datetime) -> str:
        _sha(candidate_sha256, "candidate identity")
        _sha(candidate_source_sha256, "candidate source")
        if type(observations) is not int or observations < 1:
            raise HoldoutBudgetError("observation request must be a positive integer")
        self._con.execute("BEGIN IMMEDIATE")
        try:
            events = self._events(holdout_id)
            if not events or events[0][0] != "BUDGET_SEALED":
                raise HoldoutBudgetError("holdout budget must be predeclared and sealed")
            if not self.verify_chain():
                raise HoldoutBudgetError("holdout exposure chain verification failed")
            body = events[0][1]
            budget = body.get("budget")
            if not isinstance(budget, dict):
                raise HoldoutBudgetError("sealed budget record is invalid")
            if _utc(decision_at) >= budget["expires_at_utc"]:
                raise HoldoutBudgetError("holdout budget is expired")
            if observations > budget["observations_per_view"]:
                raise HoldoutBudgetError("candidate request exceeds the predeclared sample per view")
            prior_views = [row for kind, row, _ in events if kind == "CANDIDATE_VIEW_AUTHORIZED"]
            if any(row["candidate_sha256"] == candidate_sha256 for row in prior_views):
                raise HoldoutBudgetError("candidate has already viewed this protected period")
            used_observations = sum(row["observations"] for row in prior_views)
            if len(prior_views) >= budget["max_candidate_views"]:
                raise HoldoutBudgetError("predeclared candidate-view budget is exhausted")
            if used_observations + observations > budget["max_observations"]:
                raise HoldoutBudgetError("predeclared holdout observation budget is exhausted")
            receipt = {
                "candidate_sha256": candidate_sha256,
                "candidate_source_sha256": candidate_source_sha256,
                "dataset_manifest_sha256": budget["dataset_manifest_sha256"],
                "period_manifest_sha256": budget["period_manifest_sha256"],
                "observations": observations, "decision_at_utc": _utc(decision_at),
                "view_ordinal": len(prior_views) + 1,
                "budget_seal_sha256": events[0][2],
            }
            digest = self._append(holdout_id, "CANDIDATE_VIEW_AUTHORIZED", receipt)
            self._con.execute("COMMIT")
            return digest
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    def exposure_report(self, holdout_id: str) -> dict[str, Any]:
        events = self._events(holdout_id)
        if not events or events[0][0] != "BUDGET_SEALED":
            raise HoldoutBudgetError("no sealed holdout budget found")
        budget = events[0][1]["budget"]
        views = [body for kind, body, _ in events if kind == "CANDIDATE_VIEW_AUTHORIZED"]
        return {"schema": "fb.holdout_exposure_report.v1", "holdout_id": holdout_id,
                "dataset_manifest_sha256": budget["dataset_manifest_sha256"],
                "period_manifest_sha256": budget["period_manifest_sha256"],
                "budget_seal_sha256": events[0][2],
                "candidate_views": views, "candidate_views_used": len(views),
                "candidate_views_remaining": budget["max_candidate_views"] - len(views),
                "observations_used": sum(row["observations"] for row in views),
                "max_observations": budget["max_observations"]}

    def verify_chain(self) -> bool:
        previous = GENESIS
        rows = self._con.execute("SELECT holdout_id,event_type,body_json,previous_hash,event_hash "
                                 "FROM holdout_events ORDER BY sequence").fetchall()
        for holdout_id, kind, body, stored_previous, stored_hash in rows:
            expected = hmac.new(self._key, (previous + holdout_id + kind + body).encode(),
                                 hashlib.sha256).hexdigest()
            if stored_previous != previous or stored_hash != expected:
                return False
            previous = expected
        return True


__all__ = ["HoldoutBudget", "HoldoutBudgetError", "HoldoutExposureLedger"]
