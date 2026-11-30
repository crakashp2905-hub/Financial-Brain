"""Frozen-budget offline-RL train/validation trial ledger with append-only outcomes."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

_SHA = re.compile(r"^[0-9a-f]{64}$")
SearchStage = Literal["TRAIN", "VALIDATION"]
TrialOutcome = Literal["SUCCESS", "FAILED"]


class OfflineRLSearchError(ValueError):
    """Invalid frozen search plan, result, or append-only ledger state."""


def _sha(value: str, name: str) -> str:
    if not isinstance(value, str) or _SHA.fullmatch(value) is None:
        raise OfflineRLSearchError(f"{name} must be lowercase SHA-256")
    return value


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise OfflineRLSearchError("trial timestamps must be timezone-aware")
    return value.astimezone(timezone.utc)


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True, slots=True)
class FrozenOfflineRLSearchPlan:
    plan_id: str
    config_sha256s: tuple[str, ...]
    train_dataset_sha256: str
    validation_dataset_sha256: str
    frozen_at: datetime
    seed: int

    def __post_init__(self) -> None:
        if not isinstance(self.plan_id, str) or not self.plan_id.strip():
            raise OfflineRLSearchError("plan ID is required")
        if (not isinstance(self.config_sha256s, tuple) or not self.config_sha256s
                or len(set(self.config_sha256s)) != len(self.config_sha256s)):
            raise OfflineRLSearchError("a fixed unique configuration budget is required")
        for value in self.config_sha256s:
            _sha(value, "configuration hash")
        _sha(self.train_dataset_sha256, "train dataset hash")
        _sha(self.validation_dataset_sha256, "validation dataset hash")
        if self.train_dataset_sha256 == self.validation_dataset_sha256:
            raise OfflineRLSearchError("train and validation datasets must be distinct")
        object.__setattr__(self, "frozen_at", _utc(self.frozen_at))
        if type(self.seed) is not int or self.seed < 0:
            raise OfflineRLSearchError("deterministic search seed must be non-negative")

    @property
    def sha256(self) -> str:
        return hashlib.sha256(_canonical({
            "schema": "fb.learning.offline_rl_search_plan.v1", "plan_id": self.plan_id,
            "config_sha256s": self.config_sha256s,
            "train_dataset_sha256": self.train_dataset_sha256,
            "validation_dataset_sha256": self.validation_dataset_sha256,
            "frozen_at": self.frozen_at.isoformat(), "seed": self.seed,
        }).encode()).hexdigest()


class OfflineRLSearchLedger:
    """One immutable fixed-budget search plan and hash-chained train/validation records."""

    def __init__(self, path: Path, plan: FrozenOfflineRLSearchPlan) -> None:
        if not isinstance(plan, FrozenOfflineRLSearchPlan):
            raise OfflineRLSearchError("frozen search plan is required")
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(self.path))
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.execute("PRAGMA foreign_keys=ON")
        self._con.execute("""CREATE TABLE IF NOT EXISTS offline_rl_search_plan (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), plan_id TEXT NOT NULL UNIQUE,
            plan_sha256 TEXT NOT NULL UNIQUE, plan_json TEXT NOT NULL)""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS offline_rl_search_events (
            sequence INTEGER PRIMARY KEY, event_id TEXT NOT NULL UNIQUE,
            config_sha256 TEXT NOT NULL, stage TEXT NOT NULL CHECK(stage IN ('TRAIN','VALIDATION')),
            outcome TEXT NOT NULL CHECK(outcome IN ('SUCCESS','FAILED')),
            metric REAL, failure_reason TEXT, occurred_at TEXT NOT NULL,
            previous_sha256 TEXT NOT NULL, event_sha256 TEXT NOT NULL, event_json TEXT NOT NULL,
            UNIQUE(config_sha256,stage))""")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS offline_rl_plan_no_update BEFORE UPDATE ON offline_rl_search_plan BEGIN SELECT RAISE(ABORT,'search plan is immutable'); END")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS offline_rl_plan_no_delete BEFORE DELETE ON offline_rl_search_plan BEGIN SELECT RAISE(ABORT,'search plan is immutable'); END")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS offline_rl_events_no_update BEFORE UPDATE ON offline_rl_search_events BEGIN SELECT RAISE(ABORT,'search events are append-only'); END")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS offline_rl_events_no_delete BEFORE DELETE ON offline_rl_search_events BEGIN SELECT RAISE(ABORT,'search events are append-only'); END")
        plan_body = {
            "plan_id": plan.plan_id, "plan_sha256": plan.sha256,
            "config_sha256s": plan.config_sha256s,
            "train_dataset_sha256": plan.train_dataset_sha256,
            "validation_dataset_sha256": plan.validation_dataset_sha256,
            "frozen_at": plan.frozen_at.isoformat(), "seed": plan.seed,
        }
        encoded = _canonical(plan_body)
        existing = self._con.execute("SELECT plan_sha256,plan_json FROM offline_rl_search_plan WHERE singleton=1").fetchone()
        if existing is None:
            self._con.execute("INSERT INTO offline_rl_search_plan VALUES (1,?,?,?)",
                              (plan.plan_id, plan.sha256, encoded))
            self._con.commit()
        elif existing != (plan.sha256, encoded):
            self._con.close()
            raise OfflineRLSearchError("ledger is already bound to a different frozen search plan")
        self.plan = plan

    def close(self) -> None:
        self._con.close()

    def record(self, *, event_id: str, config_sha256: str, stage: str, outcome: str,
               occurred_at: datetime, metric: float | None = None,
               failure_reason: str | None = None) -> bool:
        if not isinstance(event_id, str) or not event_id.strip():
            raise OfflineRLSearchError("event ID is required")
        if config_sha256 not in self.plan.config_sha256s:
            raise OfflineRLSearchError("configuration is outside the frozen search budget")
        if stage not in {"TRAIN", "VALIDATION"}:
            raise OfflineRLSearchError("only TRAIN and VALIDATION results may be used for tuning")
        if outcome not in {"SUCCESS", "FAILED"}:
            raise OfflineRLSearchError("trial outcome must be SUCCESS or FAILED")
        if outcome == "SUCCESS":
            if metric is None or isinstance(metric, bool) or not isinstance(metric, (int, float)):
                raise OfflineRLSearchError("successful trial requires a finite stage metric")
            if not math_isfinite(metric):
                raise OfflineRLSearchError("successful trial metric must be finite")
            if failure_reason is not None:
                raise OfflineRLSearchError("successful trial cannot carry a failure reason")
        elif not isinstance(failure_reason, str) or not failure_reason.strip():
            raise OfflineRLSearchError("every failed run needs a recorded failure reason")
        at = _utc(occurred_at)
        if at < self.plan.frozen_at:
            raise OfflineRLSearchError("trial result cannot predate the frozen plan")
        self._con.execute("BEGIN IMMEDIATE")
        try:
            previous_row = self._con.execute(
                "SELECT event_sha256 FROM offline_rl_search_events ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            previous = str(previous_row[0]) if previous_row else "0" * 64
            body = {"schema": "fb.learning.offline_rl_trial_event.v1", "event_id": event_id,
                    "plan_sha256": self.plan.sha256, "config_sha256": config_sha256,
                    "stage": stage, "outcome": outcome, "metric": metric,
                    "failure_reason": failure_reason, "occurred_at": at.isoformat(),
                    "previous_sha256": previous}
            encoded = _canonical(body)
            digest = hashlib.sha256(encoded.encode()).hexdigest()
            sequence = int(self._con.execute(
                "SELECT COALESCE(MAX(sequence),0)+1 FROM offline_rl_search_events"
            ).fetchone()[0])
            self._con.execute("INSERT INTO offline_rl_search_events VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                              (sequence, event_id, config_sha256, stage, outcome, metric,
                               failure_reason, at.isoformat(), previous, digest, encoded))
            self._con.commit()
        except sqlite3.IntegrityError as exc:
            self._con.rollback()
            raise OfflineRLSearchError("duplicate event or config/stage result is not allowed") from exc
        except Exception:
            self._con.rollback()
            raise
        return True

    def events(self) -> tuple[dict[str, object], ...]:
        return tuple(json.loads(row[0]) for row in self._con.execute(
            "SELECT event_json FROM offline_rl_search_events ORDER BY sequence").fetchall())

    def complete(self) -> bool:
        expected = {(config, stage) for config in self.plan.config_sha256s
                    for stage in ("TRAIN", "VALIDATION")}
        observed = {(str(config), str(stage)) for config, stage in self._con.execute(
            "SELECT config_sha256,stage FROM offline_rl_search_events").fetchall()}
        return observed == expected

    def verify(self) -> bool:
        plan_row = self._con.execute("SELECT plan_sha256,plan_json FROM offline_rl_search_plan WHERE singleton=1").fetchone()
        if plan_row != (self.plan.sha256, _canonical({
            "plan_id": self.plan.plan_id, "plan_sha256": self.plan.sha256,
            "config_sha256s": self.plan.config_sha256s,
            "train_dataset_sha256": self.plan.train_dataset_sha256,
            "validation_dataset_sha256": self.plan.validation_dataset_sha256,
            "frozen_at": self.plan.frozen_at.isoformat(), "seed": self.plan.seed,
        })):
            return False
        previous = "0" * 64
        rows = self._con.execute("""SELECT sequence,event_id,config_sha256,stage,outcome,metric,
            failure_reason,occurred_at,previous_sha256,event_sha256,event_json
            FROM offline_rl_search_events ORDER BY sequence""").fetchall()
        for expected, row in enumerate(rows, start=1):
            sequence, event_id, config, stage, outcome, metric, failure, occurred, prior, digest, body = row
            if (sequence != expected or prior != previous or config not in self.plan.config_sha256s
                    or stage not in {"TRAIN", "VALIDATION"}
                    or outcome not in {"SUCCESS", "FAILED"}
                    or hashlib.sha256(body.encode()).hexdigest() != digest):
                return False
            try:
                decoded = json.loads(body)
            except (TypeError, json.JSONDecodeError):
                return False
            if (decoded.get("event_id") != event_id or decoded.get("config_sha256") != config
                    or decoded.get("stage") != stage or decoded.get("outcome") != outcome
                    or decoded.get("metric") != metric or decoded.get("failure_reason") != failure
                    or decoded.get("occurred_at") != occurred or decoded.get("previous_sha256") != prior
                    or decoded.get("plan_sha256") != self.plan.sha256):
                return False
            previous = digest
        return True


def math_isfinite(value: float) -> bool:
    return value == value and value not in (float("inf"), float("-inf"))


__all__ = ["FrozenOfflineRLSearchPlan", "OfflineRLSearchError", "OfflineRLSearchLedger",
           "SearchStage", "TrialOutcome"]
