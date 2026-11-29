"""Bounded, prospective allocation of research effort across preregistered hypotheses.

The planner allocates abstract research units only. It never runs a strategy, reads market
data, or places orders. Historical performance metrics are deliberately absent from the
proposal schema: priority uses preregistered evidence strength, expected information gain,
and the allocator's own append-only allocation history.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from pathlib import Path
from typing import Any


SCHEMA = "fb.research-budget-plan.v1"
REQUEST_SCHEMA = "fb.research-budget-request.v1"
LEDGER_TABLE = "research_budget_plans"
MIN_PRIOR_EVIDENCE = 0.5
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CONTRACT_FIELDS = frozenset({
    "baseline_hypothesis_id", "cost_model_sha256", "data_manifest_sha256",
    "data_cutoff_utc", "primary_metric", "minimum_observations", "protocol_version",
})


class ResearchBudgetError(ValueError):
    """A research allocation request is malformed or violates its budget contract."""


class ResearchBudgetConflict(ResearchBudgetError):
    """A plan ID or candidate ID was reused with conflicting or already-recorded content."""


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ResearchBudgetError(f"{label} must be a non-empty stable identifier")
    return value


def _unit_interval(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ResearchBudgetError(f"{label} must be a finite number in [0, 1]")
    result = float(value)
    if not 0.0 <= result <= 1.0:
        raise ResearchBudgetError(f"{label} must be a finite number in [0, 1]")
    return result


def _check_sha(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ResearchBudgetError(f"{label} must be a lowercase SHA-256 digest")
    return value


@dataclass(frozen=True)
class ResearchBudgetProposal:
    """One preregistered research candidate with an explicit effort estimate."""

    hypothesis_id: str
    parent_hypothesis_id: str
    family_id: str
    mechanism_id: str
    prior_evidence_strength: float
    expected_information_gain: float
    resource_units: int
    evidence_refs: tuple[dict[str, str], ...]
    evaluation_contract: dict[str, Any]

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ResearchBudgetProposal:
        expected = {
            "hypothesis_id", "parent_hypothesis_id", "family_id", "mechanism_id",
            "prior_evidence_strength", "expected_information_gain", "resource_units",
            "evidence_refs", "evaluation_contract",
        }
        if not isinstance(raw, dict) or set(raw) != expected:
            raise ResearchBudgetError("proposal must contain exactly the supported preregistration fields")
        if not isinstance(raw["evidence_refs"], (list, tuple)) or not isinstance(raw["evaluation_contract"], dict):
            raise ResearchBudgetError("evidence_refs and evaluation_contract must be JSON objects/lists")
        proposal = cls(
            hypothesis_id=raw["hypothesis_id"],
            parent_hypothesis_id=raw["parent_hypothesis_id"],
            family_id=raw["family_id"],
            mechanism_id=raw["mechanism_id"],
            prior_evidence_strength=raw["prior_evidence_strength"],
            expected_information_gain=raw["expected_information_gain"],
            resource_units=raw["resource_units"],
            evidence_refs=tuple(raw["evidence_refs"]),
            evaluation_contract=raw["evaluation_contract"],
        )
        proposal.validate()
        return proposal

    def validate(self) -> None:
        for name in ("hypothesis_id", "parent_hypothesis_id", "family_id", "mechanism_id"):
            _identifier(getattr(self, name), name)
        if self.hypothesis_id == self.parent_hypothesis_id:
            raise ResearchBudgetError("hypothesis must be a new descendant of its parent")
        _unit_interval(self.prior_evidence_strength, "prior_evidence_strength")
        _unit_interval(self.expected_information_gain, "expected_information_gain")
        if isinstance(self.resource_units, bool) or not isinstance(self.resource_units, int) or self.resource_units < 1:
            raise ResearchBudgetError("resource_units must be a positive integer")
        if self.prior_evidence_strength < MIN_PRIOR_EVIDENCE:
            raise ResearchBudgetError(
                f"prior_evidence_strength must be at least {MIN_PRIOR_EVIDENCE} to be considered promising"
            )
        if self.expected_information_gain <= 0:
            raise ResearchBudgetError("expected_information_gain must be greater than zero")
        if not self.evidence_refs:
            raise ResearchBudgetError("at least one source-linked prior evidence reference is required")
        seen_refs: set[str] = set()
        for ref in self.evidence_refs:
            if not isinstance(ref, dict) or set(ref) != {"source_id", "sha256"}:
                raise ResearchBudgetError("each evidence reference must contain exactly source_id and sha256")
            source_id = _identifier(ref["source_id"], "evidence source_id")
            _check_sha(ref["sha256"], "evidence sha256")
            if source_id in seen_refs:
                raise ResearchBudgetError("evidence source_id values must be unique")
            seen_refs.add(source_id)

        contract = self.evaluation_contract
        if not isinstance(contract, dict) or set(contract) != _CONTRACT_FIELDS:
            raise ResearchBudgetError(
                "evaluation_contract must preregister baseline, data/cost hashes, UTC cutoff, "
                "primary metric, minimum observations, and protocol version"
            )
        _identifier(contract["baseline_hypothesis_id"], "baseline_hypothesis_id")
        _check_sha(contract["cost_model_sha256"], "cost_model_sha256")
        _check_sha(contract["data_manifest_sha256"], "data_manifest_sha256")
        cutoff = contract["data_cutoff_utc"]
        if not isinstance(cutoff, str):
            raise ResearchBudgetError("data_cutoff_utc must be an ISO-8601 UTC timestamp")
        try:
            parsed_cutoff = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ResearchBudgetError("data_cutoff_utc must be an ISO-8601 UTC timestamp") from exc
        if parsed_cutoff.tzinfo is None or parsed_cutoff.utcoffset() != timezone.utc.utcoffset(parsed_cutoff):
            raise ResearchBudgetError("data_cutoff_utc must include a UTC offset")
        _identifier(contract["primary_metric"], "primary_metric")
        observations = contract["minimum_observations"]
        if isinstance(observations, bool) or not isinstance(observations, int) or observations < 1:
            raise ResearchBudgetError("minimum_observations must be a positive integer")
        _identifier(contract["protocol_version"], "protocol_version")
        try:
            _canonical(asdict(self))
        except (TypeError, ValueError) as exc:
            raise ResearchBudgetError("proposal contains non-canonical JSON values") from exc

    def as_json(self) -> dict[str, Any]:
        self.validate()
        result = asdict(self)
        result["evidence_refs"] = [dict(ref) for ref in self.evidence_refs]
        return result

    @property
    def proposal_sha256(self) -> str:
        return _sha256(_canonical(self.as_json()))


def _request(raw: dict[str, Any]) -> dict[str, Any]:
    expected = {"schema", "plan_id", "period_id", "period_budget_units", "max_family_share", "proposals"}
    if not isinstance(raw, dict) or set(raw) != expected:
        raise ResearchBudgetError("request must contain exactly the supported v1 fields")
    if raw["schema"] != REQUEST_SCHEMA:
        raise ResearchBudgetError("unsupported research budget request schema")
    request = dict(raw)
    _identifier(request["plan_id"], "plan_id")
    _identifier(request["period_id"], "period_id")
    budget = request["period_budget_units"]
    if isinstance(budget, bool) or not isinstance(budget, int) or not 1 <= budget <= 100_000:
        raise ResearchBudgetError("period_budget_units must be an integer in [1, 100000]")
    try:
        share = Decimal(str(request["max_family_share"]))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ResearchBudgetError("max_family_share must be a finite decimal in (0, 1]") from exc
    if not share.is_finite() or not Decimal(0) < share <= Decimal(1):
        raise ResearchBudgetError("max_family_share must be a finite decimal in (0, 1]")
    if int((Decimal(budget) * share).to_integral_value(rounding=ROUND_FLOOR)) < 1:
        raise ResearchBudgetError("max_family_share must permit at least one whole resource unit per family")
    proposals = request["proposals"]
    if not isinstance(proposals, list) or not proposals or len(proposals) > 1000:
        raise ResearchBudgetError("proposals must be a non-empty list of at most 1000 candidates")
    parsed = [ResearchBudgetProposal.from_dict(item) for item in proposals]
    ids = [item.hypothesis_id for item in parsed]
    if len(ids) != len(set(ids)):
        raise ResearchBudgetError("proposal hypothesis_id values must be unique within a plan")
    return {
        "schema": REQUEST_SCHEMA,
        "plan_id": request["plan_id"],
        "period_id": request["period_id"],
        "period_budget_units": budget,
        "max_family_share": format(share.normalize(), "f"),
        "proposals": [item.as_json() for item in parsed],
    }


def _build_report(request: dict[str, Any], prior_records: list[dict[str, Any]]) -> dict[str, Any]:
    period = request["period_id"]
    period_budget = request["period_budget_units"]
    family_share = Decimal(request["max_family_share"])
    family_cap = int((Decimal(period_budget) * family_share).to_integral_value(rounding=ROUND_FLOOR))
    if family_cap < 1:
        raise ResearchBudgetError("max_family_share must permit at least one whole resource unit per family")
    prior_period_records = [record for record in prior_records if record["request"]["period_id"] == period]
    if any(record["request"]["period_budget_units"] != period_budget
           or record["request"]["max_family_share"] != request["max_family_share"]
           for record in prior_period_records):
        raise ResearchBudgetConflict("period budget and family cap cannot change within an allocation period")

    spent_period = 0
    family_spent_period: dict[str, int] = {}
    family_spent_lifetime: dict[str, int] = {}
    family_trial_counts: dict[str, int] = {}
    funded_mechanisms: set[tuple[str, str]] = set()
    prior_hypothesis_ids: set[str] = set()
    hypothesis_family: dict[str, str] = {}
    parent_family: dict[str, str] = {}
    for record in prior_records:
        for proposal in record["request"]["proposals"]:
            prior_hypothesis_ids.add(proposal["hypothesis_id"])
            family = proposal["family_id"]
            family_trial_counts[family] = family_trial_counts.get(family, 0) + 1
            previous = hypothesis_family.setdefault(proposal["hypothesis_id"], family)
            if previous != family:
                raise ResearchBudgetConflict("historical hypothesis family lineage is inconsistent")
            previous_parent_family = parent_family.setdefault(proposal["parent_hypothesis_id"], family)
            if previous_parent_family != family:
                raise ResearchBudgetConflict("historical descendants split a parent across strategy families")
        for allocation in record["report"]["allocations"]:
            family = allocation["family_id"]
            units = allocation["resource_units"]
            family_spent_lifetime[family] = family_spent_lifetime.get(family, 0) + units
            funded_mechanisms.add((family, allocation["mechanism_id"]))
            if record["request"]["period_id"] == period:
                spent_period += units
                family_spent_period[family] = family_spent_period.get(family, 0) + units

    if spent_period > period_budget:
        raise ResearchBudgetConflict("verified allocation history exceeds the period budget")
    remaining = period_budget - spent_period
    proposals = [ResearchBudgetProposal.from_dict(item) for item in request["proposals"]]
    proposed_family = {proposal.hypothesis_id: proposal.family_id for proposal in proposals}
    historical_family_trials = dict(family_trial_counts)
    proposed_parent_family: dict[str, str] = {}
    for proposal in proposals:
        sibling_family = proposed_parent_family.setdefault(
            proposal.parent_hypothesis_id, proposal.family_id
        )
        if sibling_family != proposal.family_id:
            raise ResearchBudgetConflict(
                "descendants of one parent cannot split family_id to reset trial history or budget"
            )
        ancestor_family = hypothesis_family.get(proposal.parent_hypothesis_id)
        if ancestor_family is None:
            ancestor_family = parent_family.get(proposal.parent_hypothesis_id)
        if ancestor_family is None:
            ancestor_family = proposed_family.get(proposal.parent_hypothesis_id)
        if ancestor_family is not None and ancestor_family != proposal.family_id:
            raise ResearchBudgetConflict(
                "descendant cannot change its parent's family_id; family trial history and budget are inherited"
            )
        sibling_family = parent_family.setdefault(proposal.parent_hypothesis_id, proposal.family_id)
        if sibling_family != proposal.family_id:
            raise ResearchBudgetConflict(
                "descendants of one parent cannot split family_id to reset trial history or budget"
            )
        hypothesis_family[proposal.hypothesis_id] = proposal.family_id
        family_trial_counts[proposal.family_id] = family_trial_counts.get(proposal.family_id, 0) + 1
    rows: dict[str, dict[str, Any]] = {}
    for proposal in proposals:
        family_usage = family_spent_lifetime.get(proposal.family_id, 0)
        family_trials = historical_family_trials.get(proposal.family_id, 0)
        prior_score = proposal.prior_evidence_strength * proposal.expected_information_gain
        under_testing_multiplier = 1.0 / math.sqrt(1.0 + family_trials)
        rows[proposal.hypothesis_id] = {
            "hypothesis_id": proposal.hypothesis_id,
            "family_id": proposal.family_id,
            "mechanism_id": proposal.mechanism_id,
            "proposal_sha256": proposal.proposal_sha256,
            "resource_units": proposal.resource_units,
            "prior_evidence_strength": proposal.prior_evidence_strength,
            "expected_information_gain": proposal.expected_information_gain,
            "prior_score": round(prior_score, 12),
            "under_testing_multiplier": round(under_testing_multiplier, 12),
            "priority_score": round(prior_score * under_testing_multiplier, 12),
            "historical_family_resource_units": family_usage,
            "historical_family_trial_count": family_trials,
            "decision": "NOT_SELECTED",
            "reason": None,
        }

    eligible = sorted(
        proposals,
        key=lambda item: (
            family_spent_lifetime.get(item.family_id, 0),
            -rows[item.hypothesis_id]["priority_score"],
            item.family_id,
            item.hypothesis_id,
        ),
    )
    selected_ids: set[str] = set()
    selected_mechanisms: set[tuple[str, str]] = set()
    if remaining <= 0:
        for row in rows.values():
            row["reason"] = "period_budget_exhausted"
    else:
        # Coverage pass: at most one candidate per family before any family receives a
        # second slot. Families with less lifetime allocation are considered first.
        ordered_families = list(dict.fromkeys(item.family_id for item in eligible))
        family_best = {family: next(item for item in eligible if item.family_id == family)
                       for family in ordered_families}
        for family in ordered_families:
            candidate = family_best[family]
            row = rows[candidate.hypothesis_id]
            mechanism_key = (candidate.family_id, candidate.mechanism_id)
            reason = _selection_block(candidate, row, prior_hypothesis_ids, funded_mechanisms,
                                      selected_mechanisms, family_spent_period, family_cap, remaining)
            if reason:
                row["reason"] = reason
                continue
            row["decision"] = "ALLOCATED"
            row["reason"] = "highest-ranked eligible candidate in its family coverage pass"
            row["allocation_round"] = 1
            selected_ids.add(candidate.hypothesis_id)
            selected_mechanisms.add(mechanism_key)
            remaining -= candidate.resource_units
            family_spent_period[family] = family_spent_period.get(family, 0) + candidate.resource_units

        # Additional slots follow the preregistered score with diminishing priority for
        # families already receiving effort; one funded mechanism is allowed per family.
        for candidate in eligible:
            if candidate.hypothesis_id in selected_ids:
                continue
            row = rows[candidate.hypothesis_id]
            mechanism_key = (candidate.family_id, candidate.mechanism_id)
            reason = _selection_block(candidate, row, prior_hypothesis_ids, funded_mechanisms,
                                      selected_mechanisms, family_spent_period, family_cap, remaining)
            if reason:
                row["reason"] = reason
                continue
            row["decision"] = "ALLOCATED"
            row["reason"] = "ranked by prior evidence, information gain, and under-testing"
            row["allocation_round"] = 2
            selected_ids.add(candidate.hypothesis_id)
            selected_mechanisms.add(mechanism_key)
            remaining -= candidate.resource_units
            family_spent_period[candidate.family_id] = (
                family_spent_period.get(candidate.family_id, 0) + candidate.resource_units
            )

    decisions = sorted(rows.values(), key=lambda row: row["hypothesis_id"])
    allocations = sorted(
        (row for row in decisions if row["decision"] == "ALLOCATED"),
        key=lambda row: (row["allocation_round"], -row["priority_score"], row["family_id"], row["hypothesis_id"]),
    )
    return {
        "schema": SCHEMA,
        "plan_id": request["plan_id"],
        "period_id": period,
        "period_budget_units": period_budget,
        "family_cap_units": family_cap,
        "used_before_plan_units": spent_period,
        "allocated_this_plan_units": sum(row["resource_units"] for row in allocations),
        "remaining_after_plan_units": remaining,
        "allocations": allocations,
        "decisions": decisions,
        "family_trial_counts": dict(sorted(family_trial_counts.items())),
        "policy": {
            "minimum_prior_evidence_strength": MIN_PRIOR_EVIDENCE,
            "selection_inputs": ["prior_evidence_strength", "expected_information_gain",
                                 "historical_family_resource_units"],
            "in_sample_performance_used": False,
            "family_share_cap_enforced": True,
            "one_candidate_per_family_in_first_pass": True,
            "one_funded_mechanism_per_family_across_ledger": True,
            "descendants_inherit_parent_family_and_trial_history": True,
        },
        "execution_allowed": False,
        "market_access": False,
        "historical_coverage_claimed_complete": False,
    }


def _selection_block(
    proposal: ResearchBudgetProposal,
    row: dict[str, Any],
    prior_hypothesis_ids: set[str],
    funded_mechanisms: set[tuple[str, str]],
    selected_mechanisms: set[tuple[str, str]],
    family_spent_period: dict[str, int],
    family_cap: int,
    remaining: int,
) -> str | None:
    if proposal.hypothesis_id in prior_hypothesis_ids:
        return "hypothesis_id_was_previously_submitted"
    mechanism_key = (proposal.family_id, proposal.mechanism_id)
    if mechanism_key in funded_mechanisms or mechanism_key in selected_mechanisms:
        return "mechanism_already_funded; register a substantively distinct mechanism"
    if family_spent_period.get(proposal.family_id, 0) + proposal.resource_units > family_cap:
        return "family_share_cap_reached"
    if proposal.resource_units > remaining:
        return "insufficient_remaining_budget_for_whole_experiment"
    return None


class ResearchBudgetLedger:
    """SQLite-backed immutable plan journal with a verifiable hash chain."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=10000")
        con.executescript(
            f"""
            CREATE TABLE IF NOT EXISTS {LEDGER_TABLE} (
                sequence INTEGER PRIMARY KEY,
                plan_id TEXT NOT NULL UNIQUE,
                record_sha256 TEXT NOT NULL UNIQUE,
                previous_sha256 TEXT NOT NULL,
                record_json TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS research_budget_plans_no_update
            BEFORE UPDATE ON {LEDGER_TABLE}
            BEGIN SELECT RAISE(ABORT, 'research budget ledger is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS research_budget_plans_no_delete
            BEFORE DELETE ON {LEDGER_TABLE}
            BEGIN SELECT RAISE(ABORT, 'research budget ledger is append-only'); END;
            """
        )
        return con

    @staticmethod
    def _verified_records(con: sqlite3.Connection) -> list[dict[str, Any]]:
        previous = "0" * 64
        records: list[dict[str, Any]] = []
        for expected_sequence, row in enumerate(con.execute(
            f"SELECT sequence, plan_id, record_sha256, previous_sha256, record_json "
            f"FROM {LEDGER_TABLE} ORDER BY sequence"
        )):
            try:
                record = json.loads(row["record_json"])
            except (json.JSONDecodeError, TypeError) as exc:
                raise ResearchBudgetError("research budget ledger contains invalid JSON") from exc
            expected_record_fields = {
                "schema", "sequence", "plan_id", "request_sha256", "request", "report",
                "recorded_at_utc", "previous_sha256", "record_sha256",
            }
            if not isinstance(record, dict) or set(record) != expected_record_fields:
                raise ResearchBudgetError(f"research budget ledger has malformed fields at row {expected_sequence}")
            if record.get("schema") != SCHEMA:
                raise ResearchBudgetError(f"research budget ledger schema mismatch at row {expected_sequence}")
            if (row["sequence"] != expected_sequence or record.get("sequence") != expected_sequence
                    or row["plan_id"] != record.get("plan_id")
                    or row["previous_sha256"] != previous
                    or record.get("previous_sha256") != previous
                    or _sha256(_canonical({key: value for key, value in record.items()
                                            if key not in {"record_sha256", "previous_sha256"}})
                               + "\nprevious=" + previous) != row["record_sha256"]
                    or record.get("record_sha256") != row["record_sha256"]):
                raise ResearchBudgetError(f"research budget ledger hash chain is invalid at row {expected_sequence}")
            raw_request = record.get("request")
            if not isinstance(raw_request, dict):
                raise ResearchBudgetError(f"research budget request is malformed at row {expected_sequence}")
            request = _request(raw_request)
            if _sha256(_canonical(request)) != record.get("request_sha256"):
                raise ResearchBudgetError(f"research budget request hash mismatch at row {expected_sequence}")
            expected_report = _build_report(request, records)
            if _canonical(expected_report) != _canonical(record.get("report")):
                raise ResearchBudgetError(f"research budget allocation semantics mismatch at row {expected_sequence}")
            records.append(record)
            previous = row["record_sha256"]
        return records

    def allocate(self, raw_request: dict[str, Any]) -> dict[str, Any]:
        request = _request(raw_request)
        request_hash = _sha256(_canonical(request))
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            records = self._verified_records(con)
            prior_match = next((record for record in records if record["plan_id"] == request["plan_id"]), None)
            if prior_match is not None:
                if prior_match["request_sha256"] != request_hash:
                    raise ResearchBudgetConflict("plan_id already exists with different request content")
                con.execute("COMMIT")
                return {**prior_match["report"], "created": False,
                        "record_sha256": prior_match["record_sha256"]}

            report = _build_report(request, records)
            sequence = len(records)
            previous = records[-1]["record_sha256"] if records else "0" * 64
            record = {
                "schema": SCHEMA, "sequence": sequence, "plan_id": request["plan_id"],
                "request_sha256": request_hash, "request": request, "report": report,
                "recorded_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                "previous_sha256": previous,
            }
            record_hash = _sha256(_canonical({key: value for key, value in record.items()
                                               if key != "previous_sha256"}) + "\nprevious=" + previous)
            record["record_sha256"] = record_hash
            con.execute(
                f"INSERT INTO {LEDGER_TABLE} (sequence, plan_id, record_sha256, previous_sha256, record_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (sequence, request["plan_id"], record_hash, previous, _canonical(record)),
            )
            con.execute("COMMIT")
            return {**report, "created": True, "record_sha256": record_hash}
        except Exception:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    def verify(self) -> bool:
        con = self._connect()
        try:
            try:
                self._verified_records(con)
            except (ResearchBudgetError, sqlite3.Error, TypeError, ValueError, KeyError):
                return False
            return True
        finally:
            con.close()

    def records(self) -> list[dict[str, Any]]:
        con = self._connect()
        try:
            return self._verified_records(con)
        finally:
            con.close()
