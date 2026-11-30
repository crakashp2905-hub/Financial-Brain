"""Durable delayed bandit feedback queue with horizon-gated exactly-once score updates."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum
from pathlib import Path

from financial_brain.learning.trajectory import RewardHorizonSpec

_ZERO = "0" * 64
_SHA = re.compile(r"^[0-9a-f]{64}$")


class DelayedFeedbackError(ValueError):
    """Invalid delayed decision, settlement, horizon, or feedback ledger event."""


class UnknownOutcomeReason(StrEnum):
    """Non-reward terminal states that must never be converted to a numeric reward."""

    MISSING = "MISSING"
    CENSORED = "CENSORED"
    INVALID = "INVALID"


def _stamp(value: datetime, field: str) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DelayedFeedbackError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _sha(value: str, field: str) -> str:
    if not isinstance(value, str) or _SHA.fullmatch(value) is None:
        raise DelayedFeedbackError(f"{field} must be a lowercase SHA-256 digest")
    return value


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


@dataclass(frozen=True, slots=True)
class ArmScore:
    arm_id: str
    settled_count: int
    cumulative_reward_bps: Decimal
    mean_reward_bps: Decimal
    last_settlement_id: str


@dataclass(frozen=True, slots=True)
class FeedbackSettlement:
    settlement_id: str
    decision_id: str
    arm_id: str
    reward_bps: Decimal
    matured_at_utc: str
    elapsed_units: int
    resolution_event: str
    source_event_sha256: str
    score: ArmScore
    settlement_sha256: str


@dataclass(frozen=True, slots=True)
class UnknownOutcome:
    decision_id: str
    arm_id: str
    status: str
    reason: UnknownOutcomeReason
    observed_at_utc: str
    source_event_sha256: str
    outcome_sha256: str


class DelayedFeedbackQueue:
    """Append-only decision/settlement journal; score aggregates update atomically at maturity."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(self.path))
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.execute("PRAGMA foreign_keys=ON")
        self._con.execute("""CREATE TABLE IF NOT EXISTS feedback_decisions (
            decision_id TEXT PRIMARY KEY, arm_id TEXT NOT NULL,
            decision_receipt_sha256 TEXT NOT NULL, horizon_json TEXT NOT NULL,
            horizon_sha256 TEXT NOT NULL, decided_at_utc TEXT NOT NULL,
            created_event_sha256 TEXT NOT NULL)""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS feedback_settlements (
            settlement_id TEXT PRIMARY KEY, decision_id TEXT UNIQUE NOT NULL,
            arm_id TEXT NOT NULL, reward_bps TEXT NOT NULL, matured_at_utc TEXT NOT NULL,
            elapsed_units INTEGER NOT NULL, resolution_event TEXT NOT NULL,
            source_event_sha256 TEXT NOT NULL, settlement_sha256 TEXT NOT NULL,
            FOREIGN KEY(decision_id) REFERENCES feedback_decisions(decision_id))""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS feedback_unknown_outcomes (
            decision_id TEXT PRIMARY KEY, arm_id TEXT NOT NULL, status TEXT NOT NULL,
            reason TEXT NOT NULL, observed_at_utc TEXT NOT NULL,
            source_event_sha256 TEXT NOT NULL, outcome_sha256 TEXT NOT NULL,
            FOREIGN KEY(decision_id) REFERENCES feedback_decisions(decision_id))""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS feedback_events (
            sequence INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL,
            event_type TEXT NOT NULL, decision_id TEXT NOT NULL, settlement_id TEXT,
            occurred_at_utc TEXT NOT NULL, payload_json TEXT NOT NULL,
            previous_event_sha256 TEXT NOT NULL, event_sha256 TEXT NOT NULL)""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS arm_score_updates (
            settlement_id TEXT PRIMARY KEY, arm_id TEXT NOT NULL,
            settled_count INTEGER NOT NULL, cumulative_reward_bps TEXT NOT NULL,
            mean_reward_bps TEXT NOT NULL, update_event_sha256 TEXT NOT NULL,
            FOREIGN KEY(settlement_id) REFERENCES feedback_settlements(settlement_id))""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS arm_scores (
            arm_id TEXT PRIMARY KEY, settled_count INTEGER NOT NULL,
            cumulative_reward_bps TEXT NOT NULL, last_settlement_id TEXT NOT NULL)""")
        for table in ("feedback_decisions", "feedback_settlements", "feedback_unknown_outcomes",
                      "feedback_events", "arm_score_updates"):
            self._con.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_update BEFORE UPDATE ON {table} "
                f"BEGIN SELECT RAISE(ABORT,'{table} is append-only'); END"
            )
            self._con.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_delete BEFORE DELETE ON {table} "
                f"BEGIN SELECT RAISE(ABORT,'{table} is append-only'); END"
            )
        self._con.commit()

    def close(self) -> None:
        self._con.close()

    def enqueue(
        self, *, decision_id: str, arm_id: str, decision_receipt_sha256: str,
        horizon: RewardHorizonSpec, decided_at: datetime,
    ) -> bool:
        if any(not isinstance(value, str) or not value.strip()
               for value in (decision_id, arm_id)):
            raise DelayedFeedbackError("decision and arm IDs are required")
        if not isinstance(horizon, RewardHorizonSpec):
            raise DelayedFeedbackError("typed reward horizon is required")
        _sha(decision_receipt_sha256, "decision_receipt_sha256")
        decided = _stamp(decided_at, "decided_at")
        horizon_body = {
            "horizon_id": horizon.horizon_id, "unit": horizon.unit.value,
            "minimum_elapsed_units": horizon.minimum_elapsed_units,
            "minimum_delay_seconds": horizon.minimum_delay_seconds,
            "resolution_event": horizon.resolution_event,
        }
        horizon_json = _canonical(horizon_body)
        horizon_hash = hashlib.sha256(horizon_json.encode("utf-8")).hexdigest()
        self._con.execute("BEGIN IMMEDIATE")
        try:
            if self._con.execute("SELECT 1 FROM feedback_decisions WHERE decision_id=?",
                                 [decision_id]).fetchone():
                raise DelayedFeedbackError("decision is already queued")
            event_hash = self._append_event(
                f"enqueue:{decision_id}", "DECISION_QUEUED", decision_id, None, decided,
                {"arm_id": arm_id, "decision_receipt_sha256": decision_receipt_sha256,
                 "horizon_sha256": horizon_hash},
            )
            self._con.execute("INSERT INTO feedback_decisions VALUES (?,?,?,?,?,?,?)", [
                decision_id, arm_id, decision_receipt_sha256, horizon_json,
                horizon_hash, decided, event_hash,
            ])
            self._con.commit()
        except Exception:
            self._con.rollback()
            raise
        return True

    def settle(
        self, *, settlement_id: str, decision_id: str, arm_id: str,
        reward_bps: Decimal, matured_at: datetime, elapsed_units: int,
        resolution_event: str, source_event_sha256: str,
    ) -> tuple[FeedbackSettlement, bool]:
        if any(not isinstance(value, str) or not value.strip()
               for value in (settlement_id, decision_id, arm_id, resolution_event)):
            raise DelayedFeedbackError("settlement, decision, arm and resolution IDs are required")
        if not isinstance(reward_bps, Decimal) or not reward_bps.is_finite():
            raise DelayedFeedbackError("settled reward must be a finite Decimal")
        if type(elapsed_units) is not int or elapsed_units < 0:
            raise DelayedFeedbackError("elapsed horizon units must be a nonnegative integer")
        source_hash = _sha(source_event_sha256, "source_event_sha256")
        matured = _stamp(matured_at, "matured_at")
        self._con.execute("BEGIN IMMEDIATE")
        try:
            prior_settlement = self._con.execute(
                "SELECT decision_id,arm_id,reward_bps,matured_at_utc,elapsed_units,"
                "resolution_event,source_event_sha256 FROM feedback_settlements WHERE settlement_id=?",
                [settlement_id],
            ).fetchone()
            requested = (decision_id, arm_id, str(reward_bps), matured, elapsed_units,
                         resolution_event, source_hash)
            if prior_settlement is not None:
                if prior_settlement != requested:
                    raise DelayedFeedbackError("settlement ID is immutable and conflicts with prior outcome")
                self._con.rollback()
                return self._settlement_from_db(settlement_id), False

            decision = self._con.execute(
                "SELECT arm_id,horizon_json,horizon_sha256,decided_at_utc "
                "FROM feedback_decisions WHERE decision_id=?", [decision_id]
            ).fetchone()
            if decision is None:
                raise DelayedFeedbackError("outcome references an unknown queued decision")
            queued_arm, horizon_json, horizon_hash, decided = decision
            if arm_id != queued_arm:
                raise DelayedFeedbackError("settled arm differs from the queued decision arm")
            if self._con.execute(
                "SELECT 1 FROM feedback_unknown_outcomes WHERE decision_id=?", [decision_id]
            ).fetchone():
                raise DelayedFeedbackError("unknown outcome is terminal and cannot be settled as reward")
            horizon = json.loads(horizon_json)
            if elapsed_units < horizon["minimum_elapsed_units"]:
                raise DelayedFeedbackError("outcome arrived before its true evaluation horizon")
            if resolution_event != horizon["resolution_event"]:
                raise DelayedFeedbackError("outcome resolution does not match the frozen horizon")
            decided_at = datetime.fromisoformat(decided.replace("Z", "+00:00"))
            matured_at_utc = datetime.fromisoformat(matured.replace("Z", "+00:00"))
            delay = (matured_at_utc - decided_at).total_seconds()
            if delay < horizon["minimum_delay_seconds"]:
                raise DelayedFeedbackError("outcome arrived before its minimum maturity time")

            current = self._con.execute(
                "SELECT settled_count,cumulative_reward_bps FROM arm_scores WHERE arm_id=?",
                [arm_id],
            ).fetchone()
            prior_count = 0 if current is None else int(current[0])
            prior_total = Decimal(0) if current is None else Decimal(current[1])
            count = prior_count + 1
            total = prior_total + reward_bps
            mean = total / Decimal(count)
            payload = {
                "arm_id": arm_id, "reward_bps": str(reward_bps),
                "matured_at_utc": matured, "elapsed_units": elapsed_units,
                "resolution_event": resolution_event,
                "source_event_sha256": source_hash, "horizon_sha256": horizon_hash,
            }
            event_hash = self._append_event(
                settlement_id, "REWARD_SETTLED", decision_id, settlement_id, matured, payload,
            )
            settlement_hash = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
            self._con.execute("INSERT INTO feedback_settlements VALUES (?,?,?,?,?,?,?,?,?)", [
                settlement_id, decision_id, arm_id, str(reward_bps), matured,
                elapsed_units, resolution_event, source_hash, settlement_hash,
            ])
            self._con.execute("INSERT INTO arm_score_updates VALUES (?,?,?,?,?,?)", [
                settlement_id, arm_id, count, str(total), str(mean), event_hash,
            ])
            self._con.execute(
                "INSERT INTO arm_scores VALUES (?,?,?,?) ON CONFLICT(arm_id) DO UPDATE SET "
                "settled_count=excluded.settled_count,cumulative_reward_bps=excluded.cumulative_reward_bps,"
                "last_settlement_id=excluded.last_settlement_id",
                [arm_id, count, str(total), settlement_id],
            )
            self._con.commit()
            return self._settlement_from_db(settlement_id), True
        except Exception:
            self._con.rollback()
            raise

    def mark_unknown(
        self, *, decision_id: str, reason: UnknownOutcomeReason, observed_at: datetime,
        source_event_sha256: str,
    ) -> tuple[UnknownOutcome, bool]:
        """Close a decision as missing/censored/invalid without fabricating a reward."""
        if not isinstance(decision_id, str) or not decision_id.strip():
            raise DelayedFeedbackError("unknown outcome needs a decision ID")
        if not isinstance(reason, UnknownOutcomeReason):
            raise DelayedFeedbackError("unknown outcome reason must use the closed reason enum")
        observed = _stamp(observed_at, "observed_at")
        source_hash = _sha(source_event_sha256, "source_event_sha256")
        self._con.execute("BEGIN IMMEDIATE")
        try:
            decision = self._con.execute(
                "SELECT arm_id,decided_at_utc FROM feedback_decisions WHERE decision_id=?",
                [decision_id],
            ).fetchone()
            if decision is None:
                raise DelayedFeedbackError("unknown outcome references an unqueued decision")
            arm_id, decided = decision
            decided_at = datetime.fromisoformat(decided.replace("Z", "+00:00"))
            observed_at_utc = datetime.fromisoformat(observed.replace("Z", "+00:00"))
            if observed_at_utc < decided_at:
                raise DelayedFeedbackError("unknown outcome cannot precede its decision")
            prior = self._con.execute(
                "SELECT arm_id,status,reason,observed_at_utc,source_event_sha256,outcome_sha256 "
                "FROM feedback_unknown_outcomes WHERE decision_id=?", [decision_id],
            ).fetchone()
            payload = {"arm_id": arm_id, "status": "UNKNOWN", "reason": reason.value,
                       "observed_at_utc": observed, "source_event_sha256": source_hash}
            outcome_hash = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
            requested = (arm_id, "UNKNOWN", reason.value, observed, source_hash, outcome_hash)
            if prior is not None:
                if prior != requested:
                    raise DelayedFeedbackError("unknown outcome is immutable and conflicts with prior status")
                self._con.rollback()
                return self._unknown_from_db(decision_id), False
            if self._con.execute(
                "SELECT 1 FROM feedback_settlements WHERE decision_id=?", [decision_id]
            ).fetchone():
                raise DelayedFeedbackError("settled reward cannot be reclassified as unknown")
            self._append_event(
                f"unknown:{decision_id}", "OUTCOME_UNKNOWN", decision_id, None,
                observed, payload,
            )
            self._con.execute("INSERT INTO feedback_unknown_outcomes VALUES (?,?,?,?,?,?,?)", [
                decision_id, arm_id, "UNKNOWN", reason.value, observed, source_hash, outcome_hash,
            ])
            self._con.commit()
            return self._unknown_from_db(decision_id), True
        except Exception:
            self._con.rollback()
            raise

    def score(self, arm_id: str) -> ArmScore | None:
        row = self._con.execute(
            "SELECT settled_count,cumulative_reward_bps,last_settlement_id FROM arm_scores WHERE arm_id=?",
            [arm_id],
        ).fetchone()
        if row is None:
            return None
        total = Decimal(row[1])
        return ArmScore(arm_id, row[0], total, total / Decimal(row[0]), row[2])

    def pending_count(self) -> int:
        row = self._con.execute(
            "SELECT COUNT(*) FROM feedback_decisions d LEFT JOIN feedback_settlements s "
            "ON d.decision_id=s.decision_id LEFT JOIN feedback_unknown_outcomes u "
            "ON d.decision_id=u.decision_id WHERE s.decision_id IS NULL AND u.decision_id IS NULL"
        ).fetchone()
        return int(row[0])

    def unknown_count(self) -> int:
        row = self._con.execute("SELECT COUNT(*) FROM feedback_unknown_outcomes").fetchone()
        return int(row[0])

    def verify(self) -> bool:
        previous = _ZERO
        events = self._con.execute(
            "SELECT sequence,event_id,event_type,decision_id,settlement_id,occurred_at_utc,"
            "payload_json,previous_event_sha256,event_sha256 FROM feedback_events ORDER BY sequence"
        ).fetchall()
        for expected, row in enumerate(events, start=1):
            sequence,event_id,event_type,decision_id,settlement_id,occurred,payload_json,prior,event_hash = row
            if sequence != expected or prior != previous:
                return False
            body = {"sequence": sequence, "event_id": event_id, "event_type": event_type,
                    "decision_id": decision_id, "settlement_id": settlement_id,
                    "occurred_at_utc": occurred, "payload": json.loads(payload_json),
                    "previous_event_sha256": prior}
            if hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest() != event_hash:
                return False
            previous = event_hash
        decision_count = self._con.execute("SELECT COUNT(*) FROM feedback_decisions").fetchone()[0]
        settlement_count = self._con.execute("SELECT COUNT(*) FROM feedback_settlements").fetchone()[0]
        unknown_count = self._con.execute("SELECT COUNT(*) FROM feedback_unknown_outcomes").fetchone()[0]
        if len(events) != decision_count + settlement_count + unknown_count:
            return False
        decision_events = {
            row[0]: row[1] for row in self._con.execute(
                "SELECT decision_id,event_sha256 FROM feedback_events "
                "WHERE event_type='DECISION_QUEUED'"
            )
        }
        decisions = self._con.execute(
            "SELECT decision_id,created_event_sha256 FROM feedback_decisions"
        ).fetchall()
        if len(decision_events) != decision_count or any(
            decision_events.get(decision_id) != event_hash
            for decision_id, event_hash in decisions
        ):
            return False
        settlement_rows = self._con.execute(
            "SELECT s.settlement_id,s.decision_id,s.arm_id,s.reward_bps,s.settlement_sha256,"
            "u.arm_id,u.settled_count,u.cumulative_reward_bps,u.mean_reward_bps,"
            "e.event_sha256 FROM feedback_settlements s "
            "LEFT JOIN arm_score_updates u USING(settlement_id) "
            "LEFT JOIN feedback_events e ON e.settlement_id=s.settlement_id "
            "AND e.event_type='REWARD_SETTLED' ORDER BY e.sequence"
        ).fetchall()
        if len(settlement_rows) != settlement_count:
            return False
        totals: dict[str, tuple[int, Decimal]] = {}
        expected_last: dict[str, str] = {}
        for (settlement_id, _decision_id, arm_id, reward_text, settlement_hash,
             update_arm, update_count, update_total, update_mean, event_hash) in settlement_rows:
            if update_arm != arm_id or event_hash is None:
                return False
            reward = Decimal(reward_text)
            count, total = totals.get(arm_id, (0, Decimal(0)))
            count += 1
            total += reward
            if (int(update_count) != count or Decimal(update_total) != total
                    or Decimal(update_mean) != total / Decimal(count)):
                return False
            event_payload = self._con.execute(
                "SELECT payload_json FROM feedback_events WHERE settlement_id=? "
                "AND event_type='REWARD_SETTLED'", [settlement_id],
            ).fetchone()
            if event_payload is None or hashlib.sha256(
                _canonical(json.loads(event_payload[0])).encode("utf-8")
            ).hexdigest() != settlement_hash:
                return False
            totals[arm_id] = (count, total)
            expected_last[arm_id] = settlement_id
        actual_scores = {
            row[0]: (int(row[1]), Decimal(row[2]), row[3])
            for row in self._con.execute(
                "SELECT arm_id,settled_count,cumulative_reward_bps,last_settlement_id FROM arm_scores"
            )
        }
        expected_scores = {
            arm_id: (count, total, expected_last[arm_id])
            for arm_id, (count, total) in totals.items()
        }
        if actual_scores != expected_scores:
            return False
        unknown_rows = self._con.execute(
            "SELECT u.decision_id,u.arm_id,u.status,u.reason,u.observed_at_utc,"
            "u.source_event_sha256,u.outcome_sha256,e.payload_json,e.event_sha256 "
            "FROM feedback_unknown_outcomes u LEFT JOIN feedback_events e "
            "ON e.decision_id=u.decision_id AND e.event_type='OUTCOME_UNKNOWN'"
        ).fetchall()
        if len(unknown_rows) != unknown_count:
            return False
        for (decision_id, arm_id, status, reason, observed, source_hash, outcome_hash,
             payload_json, _event_hash) in unknown_rows:
            expected_payload = {"arm_id": arm_id, "status": status, "reason": reason,
                                "observed_at_utc": observed,
                                "source_event_sha256": source_hash}
            if (status != "UNKNOWN" or payload_json is None
                    or json.loads(payload_json) != expected_payload
                    or hashlib.sha256(_canonical(expected_payload).encode("utf-8")).hexdigest()
                    != outcome_hash):
                return False
            if self._con.execute(
                "SELECT 1 FROM feedback_settlements WHERE decision_id=?", [decision_id]
            ).fetchone():
                return False
        return True

    def _append_event(self, event_id: str, event_type: str, decision_id: str,
                      settlement_id: str | None, occurred: str,
                      payload: dict[str, object]) -> str:
        row = self._con.execute(
            "SELECT sequence,event_sha256 FROM feedback_events ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        sequence, previous = (1, _ZERO) if row is None else (row[0] + 1, row[1])
        body = {"sequence": sequence, "event_id": event_id, "event_type": event_type,
                "decision_id": decision_id, "settlement_id": settlement_id,
                "occurred_at_utc": occurred, "payload": payload,
                "previous_event_sha256": previous}
        event_hash = hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()
        self._con.execute("INSERT INTO feedback_events VALUES (?,?,?,?,?,?,?,?,?)", [
            sequence, event_id, event_type, decision_id, settlement_id, occurred,
            _canonical(payload), previous, event_hash,
        ])
        return event_hash

    def _settlement_from_db(self, settlement_id: str) -> FeedbackSettlement:
        row = self._con.execute(
            "SELECT decision_id,arm_id,reward_bps,matured_at_utc,elapsed_units,"
            "resolution_event,source_event_sha256,settlement_sha256 "
            "FROM feedback_settlements WHERE settlement_id=?", [settlement_id],
        ).fetchone()
        score = self.score(row[1])
        assert score is not None
        return FeedbackSettlement(settlement_id, row[0], row[1], Decimal(row[2]), row[3],
                                  row[4], row[5], row[6], score, row[7])

    def _unknown_from_db(self, decision_id: str) -> UnknownOutcome:
        row = self._con.execute(
            "SELECT arm_id,status,reason,observed_at_utc,source_event_sha256,outcome_sha256 "
            "FROM feedback_unknown_outcomes WHERE decision_id=?", [decision_id],
        ).fetchone()
        return UnknownOutcome(decision_id, row[0], row[1], UnknownOutcomeReason(row[2]),
                              row[3], row[4], row[5])


__all__ = [
    "ArmScore", "DelayedFeedbackError", "DelayedFeedbackQueue", "FeedbackSettlement",
    "UnknownOutcome", "UnknownOutcomeReason",
]
