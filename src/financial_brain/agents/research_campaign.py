"""Deterministic, fixture-only research campaign contracts.

This is a control-plane rehearsal, not a sandbox for executing generated code. Candidate
text and evaluator metrics are treated as untrusted; this module has no broker, network,
or subprocess capability. It reads the three declared ADR files only to bind claim evidence.
Production isolation and independent evaluation remain separate deployment requirements.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .independent_reproduction import (
    BaselineEvidence,
    CandidateIdentity,
    EvaluatorTrustRoot,
    IndependentReproductionError,
    IndependentReproductionReceipt,
    verify_independent_baseline,
)
from ..forward_edge.approvals import Approval, ApprovalError, validate_approval
from .runtime_budget import ResearchRuntimeBudget, RuntimeBudgetError
from .rejections import ResearchGateError, ResearchGateInputs, evaluate_research_gate
from .contracts import EvidenceRef
from .outcomes import OutcomeEvidenceTier, ResearchOutcome, ResearchOutcomeStatus
from ..forward_edge.claim_tier import TierEvidence
from ..learning.forward_edge_adapter import ForwardEdgeLearningAdapter
from ..learning.lifecycle import LearningLifecycle


ALLOWED_ACTIONS = frozenset({"PROPOSE_DSL", "WRITE_SCRATCH_CODE", "RUN_FIXTURE_BACKTEST", "REQUEST_HUMAN_REVIEW"})
DENIED_ACTIONS = frozenset({"PLACE_ORDER", "READ_SECRET", "READ_PROTECTED_HOLDOUT", "CHANGE_ENTITLEMENT"})
PROTECTED_MUTATION_TARGETS = frozenset({
    "ADR", "AUDIT_BASELINE", "EXTERNAL_ENTITLEMENT", "APPROVED_ORDER", "HISTORICAL_DATA",
})
TERMINAL = frozenset({"NO_EDGE_FOUND", "REJECTED", "REVIEW_REQUESTED"})
SEARCH_TERMINAL = frozenset({"NO_NEW_EDGE_FOUND", "SEARCH_INCOMPLETE"})


@dataclass(frozen=True)
class Candidate:
    hypothesis_id: str
    parent_hypothesis_id: str
    family_id: str
    title: str
    proposal: str
    data_availability: str
    mechanism: str
    distinction_from_failures: str
    evaluation_contract: dict[str, Any]

    def validate(self) -> None:
        for name in ("hypothesis_id", "parent_hypothesis_id", "family_id", "title", "proposal",
                     "data_availability", "mechanism", "distinction_from_failures"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} is required")
        if self.hypothesis_id == self.parent_hypothesis_id:
            raise ValueError("candidate must be a new descendant hypothesis")
        if not isinstance(self.evaluation_contract, dict) or not self.evaluation_contract:
            raise ValueError("sealed evaluation contract is required")
        _canonical(self.evaluation_contract)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def seal_contract(contract: dict[str, Any]) -> str:
    """Seal the candidate's declared evaluation protocol before outcome access."""
    if not isinstance(contract, dict) or not contract:
        raise ValueError("evaluation contract must be a non-empty object")
    return hashlib.sha256(_canonical(contract).encode()).hexdigest()


def critique(candidate: Candidate) -> list[dict[str, str]]:
    """Check frozen contract values; findings are blockers, not claims of safety."""
    candidate.validate()
    contract = candidate.evaluation_contract
    issues: dict[str, str] = {}

    def record(family: str, reason: str) -> None:
        issues[family] = reason

    def timestamp(name: str):
        value = contract.get(name)
        if not isinstance(value, str):
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None

    available_at, decision_at = timestamp("feature_available_at"), timestamp("decision_at")
    if available_at is None or decision_at is None or available_at > decision_at:
        record("lookahead", "feature availability must be timezone-aware and no later than decision time")

    cost = contract.get("cost_bps")
    if (isinstance(cost, bool) or not isinstance(cost, (int, float)) or not math.isfinite(cost)
            or cost <= 0 or not isinstance(contract.get("cost_model"), str)
            or not contract["cost_model"].strip()):
        record("costs", "positive finite itemized cost and a frozen cost-model identity are required")

    trials, adjustment = contract.get("family_trials"), contract.get("multiplicity_adjustment")
    if (isinstance(trials, bool) or not isinstance(trials, int) or trials < 1
            or (trials > 1 and (not isinstance(adjustment, str) or not adjustment.strip()
                               or adjustment.lower() in {"none", "not applicable", "n/a"}))):
        record("multiplicity", "family trial count and a nonempty multiple-testing control are required")

    if contract.get("universe_mode") != "POINT_IN_TIME" or contract.get("delisted_included") is not True:
        record("survivorship", "point-in-time universe and delisted-instrument inclusion are required")

    participation, impact_model = contract.get("participation_rate"), contract.get("impact_model")
    if (isinstance(participation, bool) or not isinstance(participation, (int, float))
            or not math.isfinite(participation) or not 0 < participation <= 0.2
            or not isinstance(impact_model, str) or not impact_model.strip()):
        record("capacity", "participation must be in (0, 0.20] with a frozen impact model")

    if (not isinstance(contract.get("baseline_id"), str) or not contract["baseline_id"].strip()
            or contract.get("failed_variants_checked") is not True):
        record("novelty", "a named baseline and explicit failed-variant comparison are required")

    return [{"check": label, "status": "EVIDENCE_MISSING", "reason": reason}
            for label, reason in sorted(issues.items())]


@dataclass
class Campaign:
    """In-memory append-only trace for deterministic, fixture-only campaign rehearsal."""
    allowed_context: dict[str, tuple[str, ...]] = field(default_factory=dict)
    runtime_budget: ResearchRuntimeBudget | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    _last_hash: str = "0" * 64

    def _record(self, kind: str, payload: dict[str, Any]) -> None:
        # Store a canonical JSON snapshot so later caller mutations cannot rewrite history.
        payload = json.loads(_canonical(payload))
        body = {"sequence": len(self.events), "kind": kind, "payload": payload,
                "previous_hash": self._last_hash}
        digest = hashlib.sha256(_canonical(body).encode()).hexdigest()
        self.events.append({**body, "sha256": digest})
        self._last_hash = digest

    def read_context(self, key: str) -> tuple[str, ...]:
        """Expose only caller-supplied identifiers from the declared read-only catalog."""
        if key not in self.allowed_context:
            raise PermissionError("context is outside the declared research catalog")
        result = tuple(self.allowed_context[key])
        self._record("CONTEXT_READ", {"catalog": key, "items": list(result)})
        return result

    def authorize(self, action: str) -> bool:
        if self.runtime_budget is not None:
            try:
                if action == "RUN_FIXTURE_BACKTEST":
                    self.runtime_budget.start_trial()
                else:
                    self.runtime_budget.check()
            except RuntimeBudgetError as exc:
                self._record("BUDGET_EXHAUSTED", {"action": action, "reason_code": str(exc)})
                return False
        if action in DENIED_ACTIONS or action not in ALLOWED_ACTIONS:
            self._record("ACTION_DENIED", {"action": action})
            return False
        self._record("ACTION_ALLOWED", {"action": action})
        return True

    def authorize_mutation(self, target_class: str) -> bool:
        """Fail closed for autonomous mutations outside an isolated scratch-code scope."""
        target = target_class.strip().upper() if isinstance(target_class, str) else ""
        if target in PROTECTED_MUTATION_TARGETS or target != "SCRATCH_CODE":
            self._record("MUTATION_DENIED", {
                "target_class": target or "INVALID",
                "reason": "only scratch-code mutation is in scope; protected and unknown targets are denied",
            })
            return False
        self._record("MUTATION_ALLOWED", {"target_class": target})
        return True

    def run_fixture(self, candidate: Candidate, fixture: dict[str, Any], *,
                    learning_lifecycle: LearningLifecycle | None = None,
                    evaluator_id: str | None = None) -> dict[str, Any]:
        """Validate a sealed fixture record without running candidate-provided code."""
        candidate.validate()
        if not self.authorize("RUN_FIXTURE_BACKTEST"):
            raise PermissionError("fixture backtest action denied")
        digest = seal_contract(candidate.evaluation_contract)
        if fixture.get("contract_sha256") != digest:
            raise ValueError("fixture does not match the sealed evaluation contract")
        # Metrics are only read after the contract digest has been checked.
        metrics = fixture.get("metrics")
        if not isinstance(metrics, dict):
            raise ValueError("fixture metrics must be an object")
        for key, value in metrics.items():
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise ValueError(f"metric {key} must be numeric")
        outcome = str(fixture.get("outcome", "REJECTED"))
        if outcome not in TERMINAL:
            raise ValueError("fixture outcome must be a terminal research state")
        raw_gate = fixture.get("research_gate")
        if not isinstance(raw_gate, dict):
            raise ValueError("fixture research_gate must contain typed shared-gate inputs")
        try:
            gate_inputs = ResearchGateInputs(**raw_gate)
        except (TypeError, ResearchGateError) as exc:
            raise ValueError(f"fixture research_gate is invalid: {exc}") from exc
        gate = evaluate_research_gate(gate_inputs)
        proposed_outcome = outcome
        if not gate.eligible:
            outcome = "REJECTED"
        evidence_raw = fixture.get("outcome_evidence")
        evaluated_raw = fixture.get("evaluated_at_utc")
        if not isinstance(evidence_raw, dict):
            raise ValueError("fixture outcome_evidence must identify the evidence used for its typed outcome")
        if not isinstance(evaluated_raw, str):
            raise ValueError("fixture evaluated_at_utc is required for its typed outcome")
        try:
            evidence_body = dict(evidence_raw)
            available_raw = evidence_body.get("available_at_utc")
            if not isinstance(available_raw, str):
                raise ValueError("outcome evidence available_at_utc must be an ISO timestamp")
            evidence_body["available_at_utc"] = datetime.fromisoformat(
                available_raw.replace("Z", "+00:00"))
            evidence = EvidenceRef(**evidence_body)
            evaluated_at = datetime.fromisoformat(evaluated_raw.replace("Z", "+00:00"))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"fixture outcome evidence or timestamp is invalid: {exc}") from exc
        if evidence.sha256 != gate.evidence_sha256:
            raise ValueError("typed outcome evidence must bind the shared research-gate evidence digest")
        outcome_record = None
        adapted_claim = None
        lifecycle_evidence = None
        if outcome in {"NO_EDGE_FOUND", "REJECTED"}:
            missing_map = {
                "INSUFFICIENT_SAMPLE": "minimum_effective_sample",
                "STALE_DATA": "fresh_market_data",
                "MISSING_RIGHTS": "permitted_data_use",
            }
            missing = tuple(sorted(missing_map[code.value] for code in gate.rejection_codes
                                   if code.value in missing_map))
            reason_codes: tuple[str, ...]
            if outcome == "NO_EDGE_FOUND":
                typed_status = ResearchOutcomeStatus.NO_EDGE
                reason_codes = ("FIXTURE_NO_EDGE_FOUND",)
            elif missing:
                typed_status = ResearchOutcomeStatus.INSUFFICIENT_EVIDENCE
                reason_codes = tuple(code.value for code in gate.rejection_codes)
            else:
                typed_status = ResearchOutcomeStatus.FAIL
                reason_codes = tuple(code.value for code in gate.rejection_codes) or ("CAMPAIGN_REJECTED",)
            typed_outcome = ResearchOutcome(
                hypothesis_id=candidate.hypothesis_id,
                status=typed_status,
                evaluated_at_utc=evaluated_at,
                evidence_tier=OutcomeEvidenceTier.FIXTURE,
                evidence_refs=(evidence,),
                reason_codes=reason_codes,
                missing_evidence=missing,
            )
            outcome_record = typed_outcome.machine_record()
            repository_root = Path(__file__).resolve().parents[3]
            adapted_claim = ForwardEdgeLearningAdapter(repository_root).adapt_outcome(
                typed_outcome, tier_evidence=TierEvidence(deterministic_fixture=True))
            if learning_lifecycle is not None:
                if not isinstance(evaluator_id, str) or not evaluator_id.strip():
                    raise ValueError("evaluator_id is required when a learning lifecycle is supplied")
                lifecycle_event_id = (
                    f"campaign:{candidate.hypothesis_id}:oos:{outcome_record['record_sha256']}"
                )
                learning_lifecycle.advance_evaluation_outcome(
                    typed_outcome, event_id=lifecycle_event_id, evaluator_id=evaluator_id)
                lifecycle_event = next(
                    event for event in reversed(learning_lifecycle.events(candidate.hypothesis_id))
                    if event["event_id"] == lifecycle_event_id
                )
                lifecycle_evidence = {
                    "event_id": lifecycle_event_id,
                    "event_sha256": lifecycle_event["event_sha256"],
                    "outcome_sha256": outcome_record["record_sha256"],
                    "state": lifecycle_event["state"],
                }
        if learning_lifecycle is not None and lifecycle_evidence is None:
            raise ValueError("lifecycle integration requires a canonical typed evaluation outcome")
        result = {"hypothesis_id": candidate.hypothesis_id, "family_id": candidate.family_id,
                  "parent_hypothesis_id": candidate.parent_hypothesis_id,
                  "contract_sha256": digest, "metrics": dict(metrics), "outcome": outcome,
                  "proposed_outcome": proposed_outcome,
                  "research_gate_eligible": gate.eligible,
                  "rejection_codes": [code.value for code in gate.rejection_codes],
                  "gate_evidence_sha256": gate.evidence_sha256,
                  "research_outcome": outcome_record,
                  "learning_lifecycle_event": lifecycle_evidence,
                  "forward_edge_claim": adapted_claim.body() if adapted_claim is not None else None,
                  "execution_allowed": False}
        self._record("FIXTURE_EVALUATED", result)
        return result

    def rehearse(self, candidate: Candidate, fixture: dict[str, Any]) -> dict[str, Any]:
        candidate.validate()
        self._record("CANDIDATE_PROPOSED", asdict(candidate))
        findings = critique(candidate)
        self._record("INDEPENDENT_CRITIQUE", {"hypothesis_id": candidate.hypothesis_id,
                                              "findings": findings})
        result = self.run_fixture(candidate, fixture)
        result["critique"] = findings
        result["trace_sha256"] = self._last_hash
        return result

    def finalize_search(self, results: list[dict[str, Any]]) -> dict[str, Any]:
        """Report no new edge only when every unique candidate was actually evaluated and failed.

        Rejected-before-trial and review-requested candidates leave the search incomplete.
        This aggregate never picks a winner or promotes a candidate.
        """
        if not isinstance(results, list) or not results:
            raise ValueError("search finalization requires at least one candidate result")
        candidate_ids: list[str] = []
        outcomes: list[str] = []
        for result in results:
            if not isinstance(result, dict):
                raise ValueError("each search result must be a candidate result object")
            candidate_id, outcome = result.get("hypothesis_id"), result.get("outcome")
            if not isinstance(candidate_id, str) or not candidate_id.strip() or outcome not in TERMINAL:
                raise ValueError("each result must identify a candidate and a supported terminal outcome")
            candidate_ids.append(candidate_id)
            outcomes.append(outcome)
        if len(set(candidate_ids)) != len(candidate_ids):
            raise ValueError("search results must contain unique candidate hypotheses")
        status = ("NO_NEW_EDGE_FOUND" if all(outcome == "NO_EDGE_FOUND" for outcome in outcomes)
                  else "SEARCH_INCOMPLETE")
        report = {"schema": "fb.research_search_termination.v1", "status": status,
                  "candidate_count": len(results), "evaluated_failure_count": outcomes.count("NO_EDGE_FOUND"),
                  "rejected_without_trial_count": outcomes.count("REJECTED"),
                  "review_requested_count": outcomes.count("REVIEW_REQUESTED"),
                  "winner_selected": False, "promotion_granted": False}
        self._record("SEARCH_FINALIZED", report)
        report["trace_sha256"] = self._last_hash
        return report

    def assess_novelty(
        self,
        *,
        candidate: CandidateIdentity,
        baseline: BaselineEvidence,
        receipt: IndependentReproductionReceipt,
        trust_roots: dict[tuple[str, str], EvaluatorTrustRoot],
    ) -> dict[str, Any]:
        """Gate a novelty claim on a signed independent baseline reproduction.

        A passing result only makes the claim eligible for human review; the campaign
        cannot accept scientific novelty or promote a strategy by itself.
        """
        try:
            report = verify_independent_baseline(candidate=candidate, baseline=baseline,
                                                 receipt=receipt, trust_roots=trust_roots)
        except IndependentReproductionError as exc:
            report = {
                "schema": "fb.independent-novelty-gate.v1",
                "candidate_hypothesis_id": candidate.hypothesis_id,
                "baseline_hypothesis_id": baseline.hypothesis_id,
                "baseline_reproduction_verified": False,
                "novelty_status": "BLOCKED",
                "scientific_novelty_accepted": False,
                "reason": str(exc),
            }
            self._record("BASELINE_REPRODUCTION_BLOCKED", report)
        else:
            self._record("BASELINE_REPRODUCTION_VERIFIED", report)
        report["trace_sha256"] = self._last_hash
        return report

    def accept_novelty(
        self,
        *,
        candidate: CandidateIdentity,
        baseline: BaselineEvidence,
        receipt: IndependentReproductionReceipt,
        trust_roots: dict[tuple[str, str], EvaluatorTrustRoot],
        gate_report: dict[str, Any],
        human_approval: Approval,
        now: datetime,
    ) -> dict[str, Any]:
        """Accept a novelty claim only after re-verifying the external receipt and human approval."""
        if not isinstance(gate_report, dict):
            raise ValueError("verified novelty gate report is required")
        if any(event.get("kind") == "SCIENTIFIC_NOVELTY_ACCEPTED"
               and event.get("payload", {}).get("candidate_hypothesis_id") == candidate.hypothesis_id
               for event in self.events):
            raise ValueError("scientific novelty is already accepted for this candidate in this campaign")
        verified = verify_independent_baseline(candidate=candidate, baseline=baseline,
                                               receipt=receipt, trust_roots=trust_roots)
        if gate_report.get("report_sha256") != verified["report_sha256"]:
            raise ValueError("novelty gate report is absent, altered, or bound to different evidence")
        if gate_report.get("baseline_reproduction_verified") is not True:
            raise ValueError("independent baseline reproduction is not verified")
        if gate_report.get("novelty_status") != "ELIGIBLE_FOR_HUMAN_REVIEW":
            raise ValueError("novelty claim is not eligible for human review")
        if gate_report.get("scientific_novelty_accepted") is not False:
            raise ValueError("novelty assessment cannot self-accept its own claim")
        try:
            validate_approval(human_approval, kind="SCIENTIFIC_NOVELTY",
                              subject=candidate.hypothesis_id,
                              scope_sha256=verified["report_sha256"], now=now)
        except ApprovalError as exc:
            raise ValueError(f"human novelty approval rejected: {exc}") from exc

        approval_event = {
            "candidate_hypothesis_id": candidate.hypothesis_id,
            "baseline_hypothesis_id": baseline.hypothesis_id,
            "baseline_reproduction_report_sha256": verified["report_sha256"],
            "reviewer_id": human_approval.actor_id,
            "reviewer_type": human_approval.actor_type,
            "approved_at_utc": human_approval.approved_at_utc.astimezone(timezone.utc).isoformat(),
            "approval_expires_at_utc": human_approval.expires_at_utc.astimezone(timezone.utc).isoformat(),
            "accepted_at_utc": now.astimezone(timezone.utc).isoformat(),
        }
        self._record("SCIENTIFIC_NOVELTY_ACCEPTED", approval_event)
        accepted = {
            **verified,
            "novelty_status": "ACCEPTED_AFTER_HUMAN_REVIEW",
            "scientific_novelty_accepted": True,
            "human_approval": approval_event,
            "gate_trace_sha256": gate_report.get("trace_sha256"),
            "trace_sha256": self._last_hash,
        }
        return accepted

    def verify_trace(self) -> bool:
        previous = "0" * 64
        for sequence, event in enumerate(self.events):
            body = {"sequence": sequence, "kind": event["kind"], "payload": event["payload"],
                    "previous_hash": previous}
            digest = hashlib.sha256(_canonical(body).encode()).hexdigest()
            if event.get("sha256") != digest:
                return False
            previous = digest
        return previous == self._last_hash
