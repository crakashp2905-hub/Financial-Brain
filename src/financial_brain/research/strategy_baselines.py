"""Pre-outcome baseline/null suite and append-only candidate trial registration."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Callable

from financial_brain.research.strategy_grammar import StrategyGrammar
from financial_brain.research.strategy_identity import semantic_strategy_sha256
from financial_brain.research.strategy_budget import (
    CandidateBudgetReceipt,
    SearchLimits,
    admit_search_candidate,
)

GENESIS = "0" * 64


class BaselineRegistrationError(PermissionError):
    """Registration is missing, duplicated, premature, or the append-only chain is invalid."""


class BaselineKind(StrEnum):
    CASH_NO_TRADE = "CASH_NO_TRADE"
    MATCHED_PASSIVE_HOLD = "MATCHED_PASSIVE_HOLD"
    MATCHED_RANDOM_TIMING = "MATCHED_RANDOM_TIMING"


def _sha(value: str, name: str) -> None:
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise BaselineRegistrationError(f"{name} must be lowercase SHA-256")


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise BaselineRegistrationError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class BaselineHypothesis:
    baseline_id: str
    kind: BaselineKind
    null_statement: str
    horizon_bars: int
    matching_contract: tuple[tuple[str, str], ...]
    random_seed: int | None = None

    def __post_init__(self) -> None:
        if not self.baseline_id or not isinstance(self.kind, BaselineKind) or not self.null_statement.strip():
            raise BaselineRegistrationError("baseline ID, allow-listed kind and null statement are required")
        if type(self.horizon_bars) is not int or self.horizon_bars < 1:
            raise BaselineRegistrationError("baseline horizon must be a positive integer")
        if not isinstance(self.matching_contract, tuple) or any(
            not isinstance(row, tuple) or len(row) != 2
            or any(not isinstance(value, str) or not value.strip() for value in row)
            for row in self.matching_contract
        ):
            raise BaselineRegistrationError("baseline matching contract must be a tuple of named values")
        if self.kind is BaselineKind.MATCHED_RANDOM_TIMING:
            if type(self.random_seed) is not int or self.random_seed < 0:
                raise BaselineRegistrationError("random-timing null requires a fixed non-negative seed")
        elif self.random_seed is not None:
            raise BaselineRegistrationError("only the random-timing baseline may declare a random seed")

    def body(self) -> dict[str, object]:
        return {
            "baseline_id": self.baseline_id,
            "kind": self.kind.value,
            "null_statement": self.null_statement,
            "horizon_bars": self.horizon_bars,
            "matching_contract": self.matching_contract,
            "random_seed": self.random_seed,
        }


@dataclass(frozen=True, slots=True)
class BaselineSuite:
    semantic_trial_sha256: str
    cost_schedule_bundle_sha256: str
    candidate_budget: CandidateBudgetReceipt
    baselines: tuple[BaselineHypothesis, ...]

    def __post_init__(self) -> None:
        _sha(self.semantic_trial_sha256, "semantic trial identity")
        _sha(self.cost_schedule_bundle_sha256, "cost schedule bundle hash")
        if (not isinstance(self.baselines, tuple) or len(self.baselines) != len(BaselineKind)
                or any(not isinstance(row, BaselineHypothesis) for row in self.baselines)):
            raise BaselineRegistrationError("every trial needs the complete three-control baseline suite")
        if {row.kind for row in self.baselines} != set(BaselineKind):
            raise BaselineRegistrationError("baseline suite must include cash, passive and random-timing nulls")
        if len({row.baseline_id for row in self.baselines}) != len(self.baselines):
            raise BaselineRegistrationError("baseline IDs must be unique")

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.strategy_baseline_suite.v1",
            "semantic_trial_sha256": self.semantic_trial_sha256,
            "cost_schedule_bundle_sha256": self.cost_schedule_bundle_sha256,
            "candidate_budget": self.candidate_budget.body(),
            "candidate_budget_receipt_sha256": self.candidate_budget.receipt_sha256,
            "baselines": [row.body() for row in sorted(self.baselines, key=lambda item: item.kind.value)],
        }

    def canonical_json(self) -> str:
        return json.dumps(self.body(), sort_keys=True, separators=(",", ":"), allow_nan=False)

    def sha256(self) -> str:
        return hashlib.sha256(self.canonical_json().encode()).hexdigest()


def build_baseline_suite(
    grammar: StrategyGrammar,
    *,
    cost_schedule_bundle_sha256: str,
    search_limits: SearchLimits,
    generation_size: int,
    population_size: int,
    mutations_for_parent: int,
    evaluations_to_date: int,
    planned_portfolio_turnover_fraction: float,
) -> BaselineSuite:
    """Create matched null declarations only; this function accepts no return series."""
    _sha(cost_schedule_bundle_sha256, "cost schedule bundle hash")
    candidate_budget = admit_search_candidate(
        grammar, search_limits, generation_size=generation_size, population_size=population_size,
        mutations_for_parent=mutations_for_parent, evaluations_to_date=evaluations_to_date,
        planned_portfolio_turnover_fraction=planned_portfolio_turnover_fraction,
    )
    identity = semantic_strategy_sha256(grammar)
    scope = grammar.instrument_scope
    primary_hypothesis = next(
        row for row in grammar.economic_hypotheses if row.hypothesis_id == grammar.candidate_hypothesis_id
    )
    matching = (
        ("asset_classes", ",".join(sorted(row.value for row in scope.asset_classes))),
        ("holding_horizon_bars", str(grammar.forecast_horizon_bars)),
        ("instrument_ids", ",".join(sorted(scope.instrument_ids)) or "ALL_SCOPED"),
        ("predicted_direction", primary_hypothesis.predicted_direction.value),
        ("turnover_matching", "same candidate signal-decision count per session before returns"),
        ("cost_schedule_bundle_sha256", cost_schedule_bundle_sha256),
        ("venues", ",".join(sorted(scope.venues))),
    )
    suite_rows = []
    for kind, statement in (
        (BaselineKind.CASH_NO_TRADE, "Candidate net return does not exceed cash after the same cost accounting."),
        (BaselineKind.MATCHED_PASSIVE_HOLD, "Candidate does not outperform passive exposure on the same eligible instruments and horizon."),
        (BaselineKind.MATCHED_RANDOM_TIMING, "Candidate timing does not outperform precommitted random timing with matched signal count, scope, horizon and frozen costs."),
    ):
        baseline_id = hashlib.sha256(f"{identity}:{kind.value}".encode()).hexdigest()
        seed = int(identity[:16], 16) if kind is BaselineKind.MATCHED_RANDOM_TIMING else None
        suite_rows.append(BaselineHypothesis(
            baseline_id, kind, statement, grammar.forecast_horizon_bars, matching, seed,
        ))
    return BaselineSuite(identity, cost_schedule_bundle_sha256, candidate_budget, tuple(suite_rows))


@dataclass(frozen=True, slots=True)
class OutcomePermit:
    semantic_trial_sha256: str
    registration_event_hash: str
    authorization_event_hash: str
    authorized_at: datetime


class BaselineTrialLedger:
    """Local hash-chained register-before-outcomes ledger; not independent timestamp custody."""

    def __init__(self, path: Path | str, *, clock: Callable[[], datetime] | None = None) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._con = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.execute("""CREATE TABLE IF NOT EXISTS baseline_trial_events (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT UNIQUE NOT NULL,
            trial_sha256 TEXT NOT NULL,
            event_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            previous_hash TEXT NOT NULL,
            event_hash TEXT NOT NULL UNIQUE)""")
        self._con.execute("CREATE UNIQUE INDEX IF NOT EXISTS baseline_trial_one_registration "
                          "ON baseline_trial_events(trial_sha256) WHERE event_type='TRIAL_REGISTERED'")

    def close(self) -> None:
        self._con.close()

    def _now(self) -> datetime:
        return _utc(self._clock(), "ledger clock")

    def _append(self, trial_id: str, event_type: str, payload: dict[str, object]) -> str:
        row = self._con.execute(
            "SELECT event_hash FROM baseline_trial_events ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        previous = row[0] if row else GENESIS
        body = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256((previous + trial_id + event_type + body).encode()).hexdigest()
        self._con.execute(
            "INSERT INTO baseline_trial_events VALUES (NULL,?,?,?,?,?,?)",
            (str(uuid.uuid4()), trial_id, event_type, body, previous, digest),
        )
        return digest

    def register_candidate(
        self,
        grammar: StrategyGrammar,
        *,
        candidate_code_sha256: str,
        cost_schedule_bundle_sha256: str,
        search_limits: SearchLimits,
        generation_size: int,
        population_size: int,
        mutations_for_parent: int,
        evaluations_to_date: int,
        planned_portfolio_turnover_fraction: float,
    ) -> tuple[BaselineSuite, str]:
        """Persist the complete baseline suite before returning a registration receipt."""
        _sha(candidate_code_sha256, "candidate code hash")
        suite = build_baseline_suite(
            grammar, cost_schedule_bundle_sha256=cost_schedule_bundle_sha256,
            search_limits=search_limits, generation_size=generation_size,
            population_size=population_size, mutations_for_parent=mutations_for_parent,
            evaluations_to_date=evaluations_to_date,
            planned_portfolio_turnover_fraction=planned_portfolio_turnover_fraction,
        )
        trial_id = suite.semantic_trial_sha256
        self._con.execute("BEGIN IMMEDIATE")
        try:
            existing = self._con.execute(
                "SELECT 1 FROM baseline_trial_events WHERE trial_sha256=? AND event_type='TRIAL_REGISTERED'",
                (trial_id,),
            ).fetchone()
            if existing:
                raise BaselineRegistrationError("semantic trial identity is already registered; duplicates share its trial")
            registered_at = self._now()
            payload: dict[str, object] = {
                "registered_at": registered_at.isoformat(),
                "candidate_code_sha256": candidate_code_sha256,
                "grammar_sha256": grammar.sha256(),
                "baseline_suite_sha256": suite.sha256(),
                "baseline_suite": suite.body(),
            }
            event_hash = self._append(trial_id, "TRIAL_REGISTERED", payload)
            self._con.execute("COMMIT")
            return suite, event_hash
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    def authorize_outcome_access(self, semantic_trial_sha256: str) -> OutcomePermit:
        """Create the required pre-return authorization event and receipt."""
        _sha(semantic_trial_sha256, "semantic trial identity")
        self._con.execute("BEGIN IMMEDIATE")
        try:
            row = self._con.execute(
                "SELECT sequence,payload_json,event_hash FROM baseline_trial_events "
                "WHERE trial_sha256=? AND event_type='TRIAL_REGISTERED'",
                (semantic_trial_sha256,),
            ).fetchone()
            if row is None:
                raise BaselineRegistrationError("candidate baseline suite must be registered before outcome access")
            registered_at = _utc(datetime.fromisoformat(json.loads(row[1])["registered_at"]), "registration time")
            authorized_at = self._now()
            if authorized_at <= registered_at:
                raise BaselineRegistrationError("outcome access must occur strictly after baseline registration")
            payload = {
                "authorized_at": authorized_at.isoformat(),
                "registration_event_hash": row[2],
                "baseline_suite_sha256": json.loads(row[1])["baseline_suite_sha256"],
            }
            event_hash = self._append(semantic_trial_sha256, "OUTCOME_ACCESS_AUTHORIZED", payload)
            self._con.execute("COMMIT")
            return OutcomePermit(semantic_trial_sha256, row[2], event_hash, authorized_at)
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    def record_outcome_result(self, permit: OutcomePermit, *, result_sha256: str) -> str:
        """Link a computed result to a recorded authorization receipt."""
        _sha(result_sha256, "outcome result hash")
        if not isinstance(permit, OutcomePermit):
            raise BaselineRegistrationError("outcome result requires a valid ledger permit")
        _sha(permit.semantic_trial_sha256, "permit semantic trial identity")
        _sha(permit.registration_event_hash, "permit registration event hash")
        _sha(permit.authorization_event_hash, "permit authorization event hash")
        _utc(permit.authorized_at, "permit authorization time")
        row = self._con.execute(
            "SELECT event_type,payload_json FROM baseline_trial_events WHERE event_hash=? AND trial_sha256=?",
            (permit.authorization_event_hash, permit.semantic_trial_sha256),
        ).fetchone()
        if row is None or row[0] != "OUTCOME_ACCESS_AUTHORIZED":
            raise BaselineRegistrationError("outcome permit is not present in this ledger")
        payload = json.loads(row[1])
        if payload.get("registration_event_hash") != permit.registration_event_hash:
            raise BaselineRegistrationError("outcome permit is not bound to the registered baseline suite")
        if _utc(datetime.fromisoformat(payload["authorized_at"]), "authorization time") != _utc(
            permit.authorized_at, "permit authorization time",
        ):
            raise BaselineRegistrationError("outcome permit authorization timestamp does not match the ledger")
        return self._append(permit.semantic_trial_sha256, "OUTCOME_RESULT_RECORDED", {
            "authorization_event_hash": permit.authorization_event_hash,
            "result_sha256": result_sha256,
        })

    def verify_chain(self) -> bool:
        previous = GENESIS
        rows = self._con.execute(
            "SELECT event_id,trial_sha256,event_type,payload_json,previous_hash,event_hash "
            "FROM baseline_trial_events ORDER BY sequence"
        ).fetchall()
        for _, trial_id, event_type, body, stored_previous, event_hash in rows:
            expected = hashlib.sha256((previous + trial_id + event_type + body).encode()).hexdigest()
            if stored_previous != previous or event_hash != expected:
                return False
            previous = event_hash
        return True


__all__ = [
    "BaselineHypothesis", "BaselineKind", "BaselineRegistrationError", "BaselineSuite",
    "BaselineTrialLedger", "OutcomePermit", "build_baseline_suite",
]
