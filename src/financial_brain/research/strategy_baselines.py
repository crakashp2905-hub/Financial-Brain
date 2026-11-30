"""Pre-outcome baseline/null suite and append-only candidate trial registration."""
from __future__ import annotations

import hashlib
import json
import math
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
from financial_brain.research.strategy_redundancy import StrategyRedundancyReport
from financial_brain.research.strategy_preregistration import (
    ProtectedBacktestPermit,
    ProtectedBacktestSpec,
)
from financial_brain.research.strategy_hypothesis_audit import (
    HypothesisTestabilityReport,
    TestabilityStatus,
)
from financial_brain.research.strategy_idea_proposal import (
    IdeaProposal,
    validate_idea_proposal,
    validate_proposal_only_materials,
)

GENESIS = "0" * 64
MAX_RESEARCH_PROMPT_BYTES = 32_768
MAX_ECONOMIC_RATIONALE_BYTES = 8_192
MAX_PARENT_IDS = 32
REQUIRED_COST_COMPONENTS = {
    "brokerage", "exchange_transaction", "regulatory", "taxes", "spread", "slippage", "market_impact",
}


class BaselineRegistrationError(PermissionError):
    """Registration is missing, duplicated, premature, or the append-only chain is invalid."""


@dataclass(frozen=True, slots=True)
class CandidateCostEstimate:
    cost_schedule_bundle_sha256: str
    evidence_sha256: str
    basis: str
    round_trip_notional_inr: float
    components_bps: tuple[tuple[str, float], ...]
    upper_bound_round_trip_cost_bps: float

    def __post_init__(self) -> None:
        _sha(self.cost_schedule_bundle_sha256, "cost schedule bundle hash")
        _sha(self.evidence_sha256, "cost estimate evidence hash")
        if not isinstance(self.basis, str) or not self.basis.strip():
            raise BaselineRegistrationError("cost estimate basis is required")
        if (isinstance(self.round_trip_notional_inr, bool)
                or not isinstance(self.round_trip_notional_inr, (int, float))
                or not math.isfinite(self.round_trip_notional_inr) or self.round_trip_notional_inr <= 0):
            raise BaselineRegistrationError("cost estimate round-trip notional must be finite and positive")
        if not isinstance(self.components_bps, tuple) or any(
            not isinstance(row, tuple) or len(row) != 2 or not isinstance(row[0], str)
            or not row[0].strip() or isinstance(row[1], bool) or not isinstance(row[1], (int, float))
            or not math.isfinite(row[1]) or row[1] < 0 for row in self.components_bps
        ):
            raise BaselineRegistrationError("cost estimate components must be named finite non-negative bps")
        names = {name for name, _ in self.components_bps}
        if len(names) != len(self.components_bps) or not REQUIRED_COST_COMPONENTS.issubset(names):
            raise BaselineRegistrationError("cost estimate must include each named execution cost component")
        total = self.upper_bound_round_trip_cost_bps
        if (isinstance(total, bool) or not isinstance(total, (int, float)) or not math.isfinite(total)
                or total < math.fsum(value for _, value in self.components_bps)):
            raise BaselineRegistrationError("round-trip cost upper bound must cover all named components")

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.candidate_cost_estimate.v1",
            "cost_schedule_bundle_sha256": self.cost_schedule_bundle_sha256,
            "evidence_sha256": self.evidence_sha256,
            "basis": self.basis,
            "round_trip_notional_inr": float(self.round_trip_notional_inr),
            "components_bps": [[name, float(value)] for name, value in self.components_bps],
            "upper_bound_round_trip_cost_bps": float(self.upper_bound_round_trip_cost_bps),
        }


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
    protected_backtest_event_hash: str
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
        self._con.execute("CREATE UNIQUE INDEX IF NOT EXISTS baseline_trial_one_protected_backtest "
                          "ON baseline_trial_events(trial_sha256) WHERE event_type='PROTECTED_BACKTEST_AUTHORIZED'")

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
        raw_researcher_prompt: str,
        parent_ids: tuple[str, ...],
        economic_rationale: str,
        cost_estimate: CandidateCostEstimate,
        redundancy_report: StrategyRedundancyReport,
        backtest_spec: ProtectedBacktestSpec,
        hypothesis_testability: HypothesisTestabilityReport,
        idea_proposal: IdeaProposal,
    ) -> tuple[BaselineSuite, str]:
        """Persist the complete baseline suite before returning a registration receipt."""
        _sha(candidate_code_sha256, "candidate code hash")
        if not isinstance(raw_researcher_prompt, str) or not raw_researcher_prompt.strip():
            raise BaselineRegistrationError("raw researcher prompt is required")
        if len(raw_researcher_prompt.encode("utf-8")) > MAX_RESEARCH_PROMPT_BYTES:
            raise BaselineRegistrationError("raw researcher prompt exceeds the append-only manifest limit")
        if (not isinstance(parent_ids, tuple) or len(parent_ids) > MAX_PARENT_IDS
                or len(parent_ids) != len(set(parent_ids))
                or any(not isinstance(value, str) or not value.strip() for value in parent_ids)):
            raise BaselineRegistrationError("parent IDs must be unique bounded non-empty strings")
        if not isinstance(economic_rationale, str) or not economic_rationale.strip():
            raise BaselineRegistrationError("economic rationale is required")
        if len(economic_rationale.encode("utf-8")) > MAX_ECONOMIC_RATIONALE_BYTES:
            raise BaselineRegistrationError("economic rationale exceeds the append-only manifest limit")
        if not isinstance(cost_estimate, CandidateCostEstimate):
            raise BaselineRegistrationError("candidate registration requires a typed cost estimate")
        if cost_estimate.cost_schedule_bundle_sha256 != cost_schedule_bundle_sha256:
            raise BaselineRegistrationError("manifest cost estimate must use the preregistered cost schedule bundle")
        if (not isinstance(redundancy_report, StrategyRedundancyReport)
                or not redundancy_report.verify_hash()
                or redundancy_report.semantic_trial_sha256 != semantic_strategy_sha256(grammar)):
            raise BaselineRegistrationError("candidate requires a valid hash-bound redundancy/effective-idea report")
        if (not isinstance(backtest_spec, ProtectedBacktestSpec)
                or backtest_spec.semantic_trial_sha256 != semantic_strategy_sha256(grammar)
                or backtest_spec.grammar_sha256 != grammar.sha256()
                or backtest_spec.cost_schedule_bundle_sha256 != cost_schedule_bundle_sha256):
            raise BaselineRegistrationError("protected backtest spec must bind exact DSL, semantic trial and costs")
        if (not isinstance(hypothesis_testability, HypothesisTestabilityReport)
                or not hypothesis_testability.verify_hash()
                or hypothesis_testability.semantic_trial_sha256 != semantic_strategy_sha256(grammar)
                or hypothesis_testability.dataset_manifest_sha256 != backtest_spec.dataset_manifest_sha256
                or hypothesis_testability.specification.hypothesis_id != grammar.candidate_hypothesis_id):
            raise BaselineRegistrationError("candidate requires a hash-bound testability audit for its primary hypothesis")
        try:
            validate_idea_proposal(idea_proposal, grammar)
        except ValueError as exc:
            raise BaselineRegistrationError(f"candidate idea proposal is invalid: {exc}") from exc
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
            if not self.verify_chain():
                raise BaselineRegistrationError("candidate manifest ledger hash chain is invalid")
            existing = self._con.execute(
                "SELECT 1 FROM baseline_trial_events WHERE trial_sha256=? AND event_type='TRIAL_REGISTERED'",
                (trial_id,),
            ).fetchone()
            if existing:
                raise BaselineRegistrationError("semantic trial identity is already registered; duplicates share its trial")
            registered_at = self._now()
            report_cutoff = _utc(redundancy_report.decision_at, "redundancy report decision time")
            if report_cutoff >= registered_at:
                raise BaselineRegistrationError("redundancy feature evidence must be available before candidate registration")
            if _utc(idea_proposal.created_at, "idea proposal creation time") >= registered_at:
                raise BaselineRegistrationError("idea proposal must predate candidate registration")
            payload: dict[str, object] = {
                "registered_at": registered_at.isoformat(),
                "candidate_code_sha256": candidate_code_sha256,
                "grammar_sha256": grammar.sha256(),
                "research_manifest": {
                    "schema": "fb.research_candidate_manifest.v1",
                    "raw_researcher_prompt": raw_researcher_prompt,
                    "generated_ast": json.loads(grammar.canonical_json()),
                    "parent_ids": list(parent_ids),
                    "generated_code_sha256": candidate_code_sha256,
                    "economic_rationale": economic_rationale,
                    "cost_estimate": cost_estimate.body(),
                    "redundancy_report": redundancy_report.body(),
                    "redundancy_report_sha256": redundancy_report.report_sha256,
                    "protected_backtest_spec": backtest_spec.body(),
                    "protected_backtest_spec_sha256": backtest_spec.sha256(),
                    "hypothesis_testability_report": hypothesis_testability.body(),
                    "hypothesis_testability_sha256": hypothesis_testability.report_sha256,
                    "idea_proposal": idea_proposal.body(),
                    "idea_proposal_sha256": idea_proposal.sha256(),
                },
                "baseline_suite_sha256": suite.sha256(),
                "baseline_suite": suite.body(),
            }
            manifest_body = payload["research_manifest"]
            payload["research_manifest_sha256"] = hashlib.sha256(
                json.dumps(manifest_body, sort_keys=True, separators=(",", ":"),
                           allow_nan=False).encode("utf-8")
            ).hexdigest()
            event_hash = self._append(trial_id, "TRIAL_REGISTERED", payload)
            self._con.execute("COMMIT")
            return suite, event_hash
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    def read_candidate_manifest(self, semantic_trial_sha256: str) -> dict[str, object]:
        """Read the immutable registration manifest after verifying its event and content hashes."""
        _sha(semantic_trial_sha256, "semantic trial identity")
        if not self.verify_chain():
            raise BaselineRegistrationError("candidate manifest ledger hash chain is invalid")
        row = self._con.execute(
            "SELECT payload_json FROM baseline_trial_events "
            "WHERE trial_sha256=? AND event_type='TRIAL_REGISTERED'",
            (semantic_trial_sha256,),
        ).fetchone()
        if row is None:
            raise BaselineRegistrationError("candidate manifest is not present in this ledger")
        payload = json.loads(row[0])
        manifest = payload.get("research_manifest")
        if not isinstance(manifest, dict):
            raise BaselineRegistrationError("candidate manifest is missing or invalid")
        digest = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":"),
                                          allow_nan=False).encode("utf-8")).hexdigest()
        if digest != payload.get("research_manifest_sha256"):
            raise BaselineRegistrationError("candidate manifest content hash does not match")
        redundancy = manifest.get("redundancy_report")
        if not isinstance(redundancy, dict):
            raise BaselineRegistrationError("candidate manifest redundancy report is missing")
        redundancy_digest = hashlib.sha256(json.dumps(
            redundancy, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()
        if redundancy_digest != manifest.get("redundancy_report_sha256"):
            raise BaselineRegistrationError("candidate redundancy report hash does not match")
        backtest_spec = manifest.get("protected_backtest_spec")
        if not isinstance(backtest_spec, dict):
            raise BaselineRegistrationError("protected backtest specification is missing")
        backtest_digest = hashlib.sha256(json.dumps(
            backtest_spec, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()
        if backtest_digest != manifest.get("protected_backtest_spec_sha256"):
            raise BaselineRegistrationError("protected backtest specification hash does not match")
        testability = manifest.get("hypothesis_testability_report")
        if not isinstance(testability, dict):
            raise BaselineRegistrationError("hypothesis testability audit is missing")
        testability_digest = hashlib.sha256(json.dumps(
            testability, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()
        if testability_digest != manifest.get("hypothesis_testability_sha256"):
            raise BaselineRegistrationError("hypothesis testability report hash does not match")
        idea_proposal = manifest.get("idea_proposal")
        if not isinstance(idea_proposal, dict):
            raise BaselineRegistrationError("candidate idea proposal is missing")
        try:
            validate_proposal_only_materials(idea_proposal)
        except ValueError as exc:
            raise BaselineRegistrationError(f"candidate proposal evidence boundary is invalid: {exc}") from exc
        idea_digest = hashlib.sha256(json.dumps(
            idea_proposal, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()
        if idea_digest != manifest.get("idea_proposal_sha256"):
            raise BaselineRegistrationError("candidate idea proposal hash does not match")
        return manifest

    def authorize_protected_backtest(self, semantic_trial_sha256: str) -> ProtectedBacktestPermit:
        """Issue one backtest permit only after a complete hash-chained DSL preregistration."""
        _sha(semantic_trial_sha256, "semantic trial identity")
        self._con.execute("BEGIN IMMEDIATE")
        try:
            if not self.verify_chain():
                raise BaselineRegistrationError("candidate manifest ledger hash chain is invalid")
            row = self._con.execute(
                "SELECT payload_json,event_hash FROM baseline_trial_events "
                "WHERE trial_sha256=? AND event_type='TRIAL_REGISTERED'",
                (semantic_trial_sha256,),
            ).fetchone()
            if row is None:
                raise BaselineRegistrationError("protected DSL preregistration must precede backtest authorization")
            registration = json.loads(row[0])
            manifest = registration.get("research_manifest", {})
            if not isinstance(manifest, dict):
                raise BaselineRegistrationError("protected DSL preregistration manifest is invalid")
            spec = manifest.get("protected_backtest_spec")
            spec_sha = manifest.get("protected_backtest_spec_sha256")
            if not isinstance(spec, dict) or not isinstance(spec_sha, str):
                raise BaselineRegistrationError("protected backtest specification is required")
            actual_spec_sha = hashlib.sha256(json.dumps(
                spec, sort_keys=True, separators=(",", ":"), allow_nan=False,
            ).encode()).hexdigest()
            if actual_spec_sha != spec_sha:
                raise BaselineRegistrationError("protected backtest specification hash does not match")
            redundancy = manifest.get("redundancy_report", {})
            if not isinstance(redundancy, dict) or redundancy.get("uncovered_feature_ids"):
                raise BaselineRegistrationError("candidate feature-history redundancy coverage is incomplete")
            if redundancy.get("redundant_filter_pairs"):
                raise BaselineRegistrationError("candidate contains invalid redundant momentum filters")
            hypothesis_audit = manifest.get("hypothesis_testability_report", {})
            hypothesis_audit_sha = manifest.get("hypothesis_testability_sha256")
            if not isinstance(hypothesis_audit, dict) or not isinstance(hypothesis_audit_sha, str):
                raise BaselineRegistrationError("candidate hypothesis testability audit is missing")
            actual_hypothesis_audit_sha = hashlib.sha256(json.dumps(
                hypothesis_audit, sort_keys=True, separators=(",", ":"), allow_nan=False,
            ).encode()).hexdigest()
            if actual_hypothesis_audit_sha != hypothesis_audit_sha:
                raise BaselineRegistrationError("candidate hypothesis testability hash does not match")
            if hypothesis_audit.get("status") != TestabilityStatus.TESTABLE.value:
                raise BaselineRegistrationError("candidate hypothesis is NOT_TESTABLE with current evidence")
            existing_backtest = self._con.execute(
                "SELECT 1 FROM baseline_trial_events "
                "WHERE trial_sha256=? AND event_type='PROTECTED_BACKTEST_AUTHORIZED'",
                (semantic_trial_sha256,),
            ).fetchone()
            if existing_backtest:
                raise BaselineRegistrationError("protected candidate backtest has already been authorized")
            registered_at = _utc(datetime.fromisoformat(registration["registered_at"]), "registration time")
            authorized_at = self._now()
            if authorized_at <= registered_at:
                raise BaselineRegistrationError("protected backtest authorization must follow preregistration")
            payload = {
                "authorized_at": authorized_at.isoformat(),
                "registration_event_sha256": row[1],
                "backtest_spec_sha256": spec_sha,
            }
            event_hash = self._append(semantic_trial_sha256, "PROTECTED_BACKTEST_AUTHORIZED", payload)
            self._con.execute("COMMIT")
            return ProtectedBacktestPermit(semantic_trial_sha256, row[1], spec_sha, event_hash, authorized_at)
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    def verify_protected_backtest_permit(
        self,
        permit: ProtectedBacktestPermit,
        grammar: StrategyGrammar,
        *,
        dataset_manifest_sha256: str,
        evaluation_protocol_sha256: str,
        decision_at: datetime,
    ) -> bool:
        """Verify the durable permit, exact DSL, data/protocol identities and declared window."""
        if not isinstance(permit, ProtectedBacktestPermit) or not isinstance(grammar, StrategyGrammar):
            raise BaselineRegistrationError("protected evaluation requires typed permit and DSL")
        if not self.verify_chain():
            raise BaselineRegistrationError("candidate manifest ledger hash chain is invalid")
        for value, name in (
            (permit.semantic_trial_sha256, "semantic trial identity"),
            (permit.registration_event_sha256, "registration event hash"),
            (permit.backtest_spec_sha256, "backtest specification hash"),
            (permit.authorization_event_sha256, "backtest authorization event hash"),
            (dataset_manifest_sha256, "dataset manifest hash"),
            (evaluation_protocol_sha256, "evaluation protocol hash"),
        ):
            _sha(value, name)
        _utc(permit.authorized_at, "backtest authorization time")
        _utc(decision_at, "protected decision time")
        auth = self._con.execute(
            "SELECT event_type,payload_json FROM baseline_trial_events WHERE event_hash=? AND trial_sha256=?",
            (permit.authorization_event_sha256, permit.semantic_trial_sha256),
        ).fetchone()
        if auth is None or auth[0] != "PROTECTED_BACKTEST_AUTHORIZED":
            raise BaselineRegistrationError("protected backtest permit is not present in this ledger")
        authorization = json.loads(auth[1])
        if authorization.get("registration_event_sha256") != permit.registration_event_sha256:
            raise BaselineRegistrationError("backtest permit is not bound to the registered DSL spec")
        if authorization.get("backtest_spec_sha256") != permit.backtest_spec_sha256:
            raise BaselineRegistrationError("backtest permit spec hash differs from the authorization event")
        if _utc(datetime.fromisoformat(authorization["authorized_at"]), "backtest authorization time") != _utc(
            permit.authorized_at, "backtest permit time",
        ):
            raise BaselineRegistrationError("backtest permit time does not match the ledger event")
        registration = self._con.execute(
            "SELECT payload_json FROM baseline_trial_events WHERE event_hash=? AND trial_sha256=?",
            (permit.registration_event_sha256, permit.semantic_trial_sha256),
        ).fetchone()
        if registration is None:
            raise BaselineRegistrationError("registered candidate event is missing")
        registration_payload = json.loads(registration[0])
        if _utc(datetime.fromisoformat(authorization["authorized_at"]), "backtest authorization time") <= _utc(
            datetime.fromisoformat(registration_payload["registered_at"]), "registration time",
        ):
            raise BaselineRegistrationError("backtest authorization did not follow DSL preregistration")
        manifest = registration_payload.get("research_manifest", {})
        spec = manifest.get("protected_backtest_spec", {}) if isinstance(manifest, dict) else {}
        if not isinstance(spec, dict):
            raise BaselineRegistrationError("protected backtest spec is missing from registration")
        if (spec.get("semantic_trial_sha256") != semantic_strategy_sha256(grammar)
                or spec.get("grammar_sha256") != grammar.sha256()
                or spec.get("dataset_manifest_sha256") != dataset_manifest_sha256
                or spec.get("evaluation_protocol_sha256") != evaluation_protocol_sha256):
            raise BaselineRegistrationError("protected backtest DSL, data or protocol differs from preregistration")
        if permit.backtest_spec_sha256 != hashlib.sha256(json.dumps(
            spec, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode()).hexdigest():
            raise BaselineRegistrationError("protected backtest spec hash differs from registration")
        start = _utc(datetime.fromisoformat(spec["window_start"]), "preregistered window start")
        end = _utc(datetime.fromisoformat(spec["window_end"]), "preregistered window end")
        at = _utc(decision_at, "protected decision time")
        if at < start or at > end:
            raise BaselineRegistrationError("protected decision time is outside the preregistered evaluation window")
        return True

    def authorize_outcome_access(self, semantic_trial_sha256: str) -> OutcomePermit:
        """Create the required pre-return authorization event and receipt."""
        _sha(semantic_trial_sha256, "semantic trial identity")
        self._con.execute("BEGIN IMMEDIATE")
        try:
            if not self.verify_chain():
                raise BaselineRegistrationError("candidate manifest ledger hash chain is invalid")
            row = self._con.execute(
                "SELECT sequence,payload_json,event_hash FROM baseline_trial_events "
                "WHERE trial_sha256=? AND event_type='TRIAL_REGISTERED'",
                (semantic_trial_sha256,),
            ).fetchone()
            if row is None:
                raise BaselineRegistrationError("candidate baseline suite must be registered before outcome access")
            registration = json.loads(row[1])
            manifest = registration.get("research_manifest", {})
            redundancy = manifest.get("redundancy_report", {}) if isinstance(manifest, dict) else {}
            if not isinstance(redundancy, dict) or not redundancy:
                raise BaselineRegistrationError("candidate redundancy report is required before outcome access")
            if redundancy.get("uncovered_feature_ids"):
                raise BaselineRegistrationError("candidate feature-history redundancy coverage is incomplete")
            if redundancy.get("redundant_filter_pairs"):
                raise BaselineRegistrationError("candidate contains invalid redundant momentum filters")
            backtest_row = self._con.execute(
                "SELECT event_hash FROM baseline_trial_events "
                "WHERE trial_sha256=? AND event_type='PROTECTED_BACKTEST_AUTHORIZED'",
                (semantic_trial_sha256,),
            ).fetchone()
            if backtest_row is None:
                raise BaselineRegistrationError("protected candidate must be preregistered and authorized before backtesting")
            registered_at = _utc(datetime.fromisoformat(registration["registered_at"]), "registration time")
            authorized_at = self._now()
            if authorized_at <= registered_at:
                raise BaselineRegistrationError("outcome access must occur strictly after baseline registration")
            payload = {
                "authorized_at": authorized_at.isoformat(),
                "registration_event_hash": row[2],
                "protected_backtest_event_hash": backtest_row[0],
                "baseline_suite_sha256": registration["baseline_suite_sha256"],
            }
            event_hash = self._append(semantic_trial_sha256, "OUTCOME_ACCESS_AUTHORIZED", payload)
            self._con.execute("COMMIT")
            return OutcomePermit(semantic_trial_sha256, row[2], backtest_row[0], event_hash, authorized_at)
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    def record_outcome_result(self, permit: OutcomePermit, *, result_sha256: str) -> str:
        """Link a computed result to a recorded authorization receipt."""
        _sha(result_sha256, "outcome result hash")
        if not self.verify_chain():
            raise BaselineRegistrationError("candidate manifest ledger hash chain is invalid")
        if not isinstance(permit, OutcomePermit):
            raise BaselineRegistrationError("outcome result requires a valid ledger permit")
        _sha(permit.semantic_trial_sha256, "permit semantic trial identity")
        _sha(permit.registration_event_hash, "permit registration event hash")
        _sha(permit.protected_backtest_event_hash, "permit protected backtest event hash")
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
        if payload.get("protected_backtest_event_hash") != permit.protected_backtest_event_hash:
            raise BaselineRegistrationError("outcome permit is not bound to its protected backtest authorization")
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
    "BaselineTrialLedger", "CandidateCostEstimate", "OutcomePermit", "ProtectedBacktestPermit",
    "ProtectedBacktestSpec", "build_baseline_suite",
]
