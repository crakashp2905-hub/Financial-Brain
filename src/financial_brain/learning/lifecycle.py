"""One append-only event stream for the preregistered research-to-review lifecycle."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from financial_brain.agents.permissions import WriteDomain, authorize_write

LearningState = Literal[
    "HYPOTHESIS", "REGISTERED", "TRAINED", "OOS_TESTED", "SHADOW",
    "FORWARD_CANDIDATE", "REVIEWED", "RETIRED",
]
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_NEXT: dict[str, str] = {
    "HYPOTHESIS": "REGISTERED",
    "REGISTERED": "TRAINED",
    "TRAINED": "OOS_TESTED",
    "OOS_TESTED": "SHADOW",
    "SHADOW": "FORWARD_CANDIDATE",
    "FORWARD_CANDIDATE": "REVIEWED",
    "REVIEWED": "RETIRED",
}
_ACTORS: dict[str, frozenset[str]] = {
    "REGISTERED": frozenset({"HUMAN_REVIEWER"}),
    "TRAINED": frozenset({"EXPERIMENT_EXECUTOR"}),
    "OOS_TESTED": frozenset({"EVALUATOR"}),
    "SHADOW": frozenset({"PAPER_OPERATOR"}),
    "FORWARD_CANDIDATE": frozenset({"EVALUATOR"}),
    "REVIEWED": frozenset({"HUMAN_REVIEWER"}),
}
_RETIREMENT_ACTORS = frozenset({"HUMAN_REVIEWER", "SYSTEM_SAFETY", "EVALUATOR"})


class LearningLifecycleError(ValueError):
    """A trial identity, transition, or append-only journal invariant is invalid."""


def _text(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value.strip() != value:
        raise LearningLifecycleError(f"{field} is required")
    return value


def _sha(value: str, field: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise LearningLifecycleError(f"{field} must be a lowercase SHA-256")
    return value


def _utc(value: datetime, field: str = "occurred_at") -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise LearningLifecycleError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _stamp(value: datetime) -> str:
    return _utc(value).isoformat().replace("+00:00", "Z")


def _canonical(value: dict[str, object]) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


@dataclass(frozen=True, slots=True)
class TrialIdentity:
    trial_id: str
    hypothesis_sha256: str
    family: str
    universe: tuple[str, ...]
    horizon: str
    dataset_version: str
    dataset_sha256: str
    feature_set: tuple[str, ...]
    feature_schema_sha256: str
    contract_bundle_sha256: str
    action_space: tuple[str, ...]
    reward_definition_sha256: str
    risk_coefficients_sha256: str
    code_sha256: str
    cost_model_sha256: str

    def __post_init__(self) -> None:
        for field in ("trial_id", "family", "horizon", "dataset_version"):
            _text(getattr(self, field), field)
        for field in ("hypothesis_sha256", "dataset_sha256", "feature_schema_sha256",
                      "contract_bundle_sha256", "reward_definition_sha256", "code_sha256",
                      "cost_model_sha256", "risk_coefficients_sha256"):
            _sha(getattr(self, field), field)
        for field in ("universe", "feature_set", "action_space"):
            values = getattr(self, field)
            if (not isinstance(values, tuple) or not values or
                    any(not isinstance(item, str) or not item.strip() for item in values) or
                    len(set(values)) != len(values)):
                raise LearningLifecycleError(f"{field} must be a nonempty unique tuple")
            object.__setattr__(self, field, tuple(sorted(values)))

    def body(self) -> dict[str, object]:
        return asdict(self)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(_canonical(self.body()).encode("utf-8")).hexdigest()


class LearningLifecycle:
    """Durable state machine with one globally hash-chained event stream."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(self.path))
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.execute("PRAGMA foreign_keys=ON")
        self._con.execute("""CREATE TABLE IF NOT EXISTS learning_trials (
            trial_id TEXT PRIMARY KEY, identity_sha256 TEXT NOT NULL UNIQUE,
            identity_json TEXT NOT NULL)""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS learning_events (
            sequence INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL, trial_id TEXT NOT NULL,
            state TEXT NOT NULL, actor_id TEXT NOT NULL, actor_type TEXT NOT NULL,
            reason TEXT NOT NULL, evidence_sha256 TEXT NOT NULL, approval_sha256 TEXT,
            occurred_at TEXT NOT NULL, previous_event_sha256 TEXT NOT NULL,
            identity_sha256 TEXT NOT NULL, event_sha256 TEXT NOT NULL, event_json TEXT NOT NULL,
            FOREIGN KEY(trial_id) REFERENCES learning_trials(trial_id))""")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS learning_trials_no_update BEFORE UPDATE ON learning_trials BEGIN SELECT RAISE(ABORT,'trial identities are immutable'); END")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS learning_trials_no_delete BEFORE DELETE ON learning_trials BEGIN SELECT RAISE(ABORT,'trial identities are immutable'); END")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS learning_events_no_update BEFORE UPDATE ON learning_events BEGIN SELECT RAISE(ABORT,'learning events are append-only'); END")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS learning_events_no_delete BEFORE DELETE ON learning_events BEGIN SELECT RAISE(ABORT,'learning events are append-only'); END")
        self._con.commit()

    def close(self) -> None:
        self._con.close()

    def create_trial(self, identity: TrialIdentity, *, event_id: str, actor_id: str,
                     actor_type: str, reason: str, evidence_sha256: str,
                     occurred_at: datetime) -> bool:
        """Record the immutable identity and initial HYPOTHESIS event atomically."""
        if not isinstance(identity, TrialIdentity):
            raise LearningLifecycleError("a frozen TrialIdentity is required")
        authorize_write(actor_type, WriteDomain.LEARNING_STATE)
        if actor_type not in {"RESEARCH_AGENT", "HUMAN_RESEARCHER"}:
            raise LearningLifecycleError("hypotheses require a research agent or human researcher")
        self._validate_common(event_id, actor_id, reason, evidence_sha256, occurred_at)
        self._con.execute("BEGIN IMMEDIATE")
        try:
            # Serialize the existence check with insertion. Without the write lock,
            # concurrent retries of the same create request can both observe absence
            # and the loser leaks a raw SQLite uniqueness error.
            existing = self._con.execute(
                "SELECT identity_sha256 FROM learning_trials WHERE trial_id=?",
                [identity.trial_id],
            ).fetchone()
            if existing is not None:
                if existing[0] != identity.sha256:
                    raise LearningLifecycleError("trial identity is immutable")
                prior = self._con.execute(
                    "SELECT event_json FROM learning_events WHERE event_id=?", [event_id]
                ).fetchone()
                if prior and self._body_matches(
                    prior[0], trial_id=identity.trial_id, state="HYPOTHESIS",
                    actor_id=actor_id, actor_type=actor_type, reason=reason,
                    evidence_sha256=evidence_sha256, approval_sha256=None, occurred_at=occurred_at,
                ):
                    self._con.rollback()
                    return False
                raise LearningLifecycleError("trial already exists or event ID conflicts")
            self._con.execute("INSERT INTO learning_trials VALUES (?,?,?)",
                              [identity.trial_id, identity.sha256, _canonical(identity.body())])
            self._append(trial_id=identity.trial_id, identity_sha256=identity.sha256,
                         state="HYPOTHESIS", event_id=event_id, actor_id=actor_id,
                         actor_type=actor_type, reason=reason, evidence_sha256=evidence_sha256,
                         approval_sha256=None, occurred_at=_utc(occurred_at))
            self._con.commit()
        except Exception:
            self._con.rollback()
            raise
        return True

    def advance(self, trial_id: str, *, state: LearningState, event_id: str,
                actor_id: str, actor_type: str, reason: str, evidence_sha256: str,
                occurred_at: datetime, approval_sha256: str | None = None) -> bool:
        """Append one permitted lifecycle transition; REVIEWED always needs human approval."""
        authorize_write(actor_type, WriteDomain.LEARNING_STATE)
        _text(trial_id, "trial_id")
        _text(state, "state")
        self._validate_common(event_id, actor_id, reason, evidence_sha256, occurred_at)
        if approval_sha256 is not None:
            _sha(approval_sha256, "approval_sha256")
        self._con.execute("BEGIN IMMEDIATE")
        try:
            # Serialize validation with append. Otherwise two SQLite connections can
            # both validate the same predecessor state and append duplicate advances.
            duplicate = self._con.execute("SELECT event_json FROM learning_events WHERE event_id=?",
                                          [event_id]).fetchone()
            if duplicate:
                if self._body_matches(duplicate[0], trial_id=trial_id, state=state, actor_id=actor_id,
                        actor_type=actor_type, reason=reason, evidence_sha256=evidence_sha256,
                        approval_sha256=approval_sha256, occurred_at=occurred_at):
                    self._con.rollback()
                    return False
                raise LearningLifecycleError("event ID is immutable and already belongs to another event")
            identity_row = self._con.execute(
                "SELECT identity_sha256 FROM learning_trials WHERE trial_id=?", [trial_id]).fetchone()
            if identity_row is None:
                raise LearningLifecycleError("unknown trial")
            current = self.status(trial_id)
            if current == "RETIRED":
                raise LearningLifecycleError("retired trials are terminal")
            expected = _NEXT.get(current)
            if state != expected and state != "RETIRED":
                raise LearningLifecycleError(f"transition {current} -> {state} is not allowed")
            if state == "RETIRED":
                if actor_type not in _RETIREMENT_ACTORS:
                    raise LearningLifecycleError(
                        "retirement requires reviewer, evaluator, or system-safety actor")
            elif actor_type not in _ACTORS[state]:
                raise LearningLifecycleError(f"{state} requires an authorized lifecycle actor")
            if state == "REVIEWED":
                if approval_sha256 is None:
                    raise LearningLifecycleError("REVIEWED requires a human approval receipt")
            elif approval_sha256 is not None:
                raise LearningLifecycleError("approval receipt is only accepted on REVIEWED")
            last_time = self._con.execute(
                "SELECT occurred_at FROM learning_events WHERE trial_id=? ORDER BY sequence DESC LIMIT 1",
                [trial_id]).fetchone()[0]
            if _utc(occurred_at) < datetime.fromisoformat(last_time.replace("Z", "+00:00")):
                raise LearningLifecycleError("trial events cannot be backdated")
            self._append(trial_id=trial_id, identity_sha256=identity_row[0], state=state,
                         event_id=event_id, actor_id=actor_id, actor_type=actor_type,
                         reason=reason, evidence_sha256=evidence_sha256,
                         approval_sha256=approval_sha256, occurred_at=_utc(occurred_at))
            self._con.commit()
        except Exception:
            self._con.rollback()
            raise
        return True

    def advance_evaluation_outcome(self, outcome: object, *, event_id: str,
                                   evaluator_id: str) -> bool:
        """Bind one typed evaluator result to its trial's OOS_TESTED event.

        The event evidence digest is the hash of the canonical ResearchOutcome record.
        This records evidence linkage only: it neither changes the outcome's evidence
        tier nor grants policy promotion, release, capital, or broker authority.
        """
        from financial_brain.agents.outcomes import ResearchOutcome, ResearchOutcomeStatus

        if not isinstance(outcome, ResearchOutcome):
            raise LearningLifecycleError("typed ResearchOutcome is required")
        if outcome.status is ResearchOutcomeStatus.PAPER_CONFIRMED:
            raise LearningLifecycleError("PAPER_CONFIRMED is not an out-of-sample evaluation outcome")
        record = outcome.machine_record()
        record_sha256 = record.get("record_sha256")
        if not isinstance(record_sha256, str):
            raise LearningLifecycleError("ResearchOutcome has no canonical record digest")
        return self.advance(
            outcome.hypothesis_id,
            state="OOS_TESTED",
            event_id=event_id,
            actor_id=evaluator_id,
            actor_type="EVALUATOR",
            reason=f"evaluation outcome {outcome.status.value} at {outcome.evidence_tier.value}",
            evidence_sha256=record_sha256,
            occurred_at=outcome.evaluated_at_utc,
        )

    def status(self, trial_id: str) -> LearningState:
        row = self._con.execute("SELECT state FROM learning_events WHERE trial_id=? ORDER BY sequence DESC LIMIT 1",
                                [trial_id]).fetchone()
        if row is None:
            raise LearningLifecycleError("unknown trial")
        return row[0]

    def identity(self, trial_id: str) -> dict[str, object]:
        row = self._con.execute("SELECT identity_json FROM learning_trials WHERE trial_id=?", [trial_id]).fetchone()
        if row is None:
            raise LearningLifecycleError("unknown trial")
        return json.loads(row[0])

    def events(self, trial_id: str | None = None) -> tuple[dict[str, object], ...]:
        if trial_id is None:
            rows = self._con.execute(
                "SELECT sequence,event_sha256,event_json FROM learning_events ORDER BY sequence"
            ).fetchall()
        else:
            rows = self._con.execute(
                "SELECT sequence,event_sha256,event_json FROM learning_events WHERE trial_id=? ORDER BY sequence",
                [trial_id],
            ).fetchall()
        return tuple({"sequence": int(sequence), **json.loads(body), "event_sha256": digest}
                     for sequence, digest, body in rows)

    def verify(self) -> bool:
        previous = "0" * 64
        states: dict[str, str] = {}
        times: dict[str, datetime] = {}
        trial_hashes: dict[str, str] = {}
        for trial_id, digest, identity_json in self._con.execute(
                "SELECT trial_id,identity_sha256,identity_json FROM learning_trials").fetchall():
            try:
                identity = json.loads(identity_json)
            except (TypeError, json.JSONDecodeError):
                return False
            if (_canonical(identity) != identity_json
                    or hashlib.sha256(identity_json.encode("utf-8")).hexdigest() != digest
                    or identity.get("trial_id") != trial_id):
                return False
            trial_hashes[trial_id] = digest
        rows = self._con.execute("SELECT sequence,event_id,trial_id,state,actor_id,actor_type,reason,"
            "evidence_sha256,approval_sha256,occurred_at,previous_event_sha256,identity_sha256,"
            "event_sha256,event_json FROM learning_events ORDER BY sequence").fetchall()
        for expected_sequence, row in enumerate(rows, start=1):
            (sequence,event_id,trial_id,state,actor_id,actor_type,reason,evidence_sha256,
             approval_sha256,occurred_at,prior,identity_sha256,event_sha256,event_json) = row
            if sequence != expected_sequence or prior != previous or trial_hashes.get(trial_id) != identity_sha256:
                return False
            if hashlib.sha256(event_json.encode("utf-8")).hexdigest() != event_sha256:
                return False
            try:
                event = json.loads(event_json)
                at = datetime.fromisoformat(occurred_at.replace("Z", "+00:00"))
            except (TypeError, ValueError, json.JSONDecodeError):
                return False
            expected_body = {"event_id":event_id,"trial_id":trial_id,"state":state,"actor_id":actor_id,
                "actor_type":actor_type,"reason":reason,"evidence_sha256":evidence_sha256,
                "approval_sha256":approval_sha256,"occurred_at":occurred_at,
                "previous_event_sha256":prior,"identity_sha256":identity_sha256}
            if event != expected_body or _canonical(event) != event_json:
                return False
            try:
                _text(event_id, "event_id")
                _text(actor_id, "actor_id")
                _text(reason, "reason")
                _sha(evidence_sha256, "evidence_sha256")
                if approval_sha256 is not None:
                    _sha(approval_sha256, "approval_sha256")
            except LearningLifecycleError:
                return False
            current = states.get(trial_id)
            if current is None:
                if (state != "HYPOTHESIS" or actor_type not in {"RESEARCH_AGENT", "HUMAN_RESEARCHER"}
                        or approval_sha256 is not None):
                    return False
            else:
                if current == "RETIRED" or (state != _NEXT.get(current) and state != "RETIRED"):
                    return False
                if state == "RETIRED":
                    if actor_type not in _RETIREMENT_ACTORS or approval_sha256 is not None:
                        return False
                elif (actor_type not in _ACTORS.get(state, frozenset())
                      or (state == "REVIEWED") != (approval_sha256 is not None)):
                    return False
            if trial_id in times and at < times[trial_id]:
                return False
            if _stamp(at) != occurred_at:
                return False
            states[trial_id], times[trial_id] = state, at
            previous = event_sha256
        return set(states) == set(trial_hashes)

    def _append(self, *, trial_id: str, identity_sha256: str, state: str, event_id: str,
                actor_id: str, actor_type: str, reason: str, evidence_sha256: str,
                approval_sha256: str | None, occurred_at: datetime) -> None:
        previous_row = self._con.execute("SELECT event_sha256 FROM learning_events ORDER BY sequence DESC LIMIT 1").fetchone()
        previous = previous_row[0] if previous_row else "0" * 64
        occurred = _stamp(occurred_at)
        body = {"event_id":event_id,"trial_id":trial_id,"state":state,"actor_id":actor_id,
            "actor_type":actor_type,"reason":reason,"evidence_sha256":evidence_sha256,
            "approval_sha256":approval_sha256,"occurred_at":occurred,
            "previous_event_sha256":previous,"identity_sha256":identity_sha256}
        encoded = _canonical(body)
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        self._con.execute("INSERT INTO learning_events VALUES (NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [event_id,trial_id,state,actor_id,actor_type,reason,evidence_sha256,approval_sha256,
             occurred,previous,identity_sha256,digest,encoded])

    @staticmethod
    def _validate_common(event_id: str, actor_id: str, reason: str,
                         evidence_sha256: str, occurred_at: datetime) -> None:
        _text(event_id, "event_id")
        _text(actor_id, "actor_id")
        _text(reason, "reason")
        _sha(evidence_sha256, "evidence_sha256")
        _utc(occurred_at)

    @staticmethod
    def _body_matches(encoded: str, *, trial_id: str, state: str, actor_id: str,
                      actor_type: str, reason: str, evidence_sha256: str,
                      approval_sha256: str | None, occurred_at: datetime) -> bool:
        try:
            body = json.loads(encoded)
        except json.JSONDecodeError:
            return False
        return all(body.get(key) == value for key, value in {
            "trial_id":trial_id,"state":state,"actor_id":actor_id,"actor_type":actor_type,
            "reason":reason,"evidence_sha256":evidence_sha256,"approval_sha256":approval_sha256,
            "occurred_at":_stamp(occurred_at)}.items())
