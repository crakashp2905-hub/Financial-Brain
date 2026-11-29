"""Deterministic, fixture-only research campaign contracts.

This is a control-plane rehearsal, not a sandbox for executing generated code. Candidate
text and evaluator metrics are treated as untrusted; this module has no broker, network,
filesystem, or subprocess capability. Production isolation and independent evaluation
remain separate deployment requirements.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from .independent_reproduction import (
    BaselineEvidence,
    CandidateIdentity,
    EvaluatorTrustRoot,
    IndependentReproductionError,
    IndependentReproductionReceipt,
    verify_independent_baseline,
)
from .independent_evaluation import (
    IndependentEvaluator,
    EvaluationTrustRoot,
    SealedEvaluationContract,
    sealed_contract_sha256,
    verify_independent_evaluation,
)
from ..forward_edge.approvals import Approval, ApprovalError, validate_approval
from .campaign_trace import CampaignTraceError, CampaignTraceStore
from .research_context import CONTEXT_CATEGORIES, ResearchContextCatalog, ResearchContextRecord


class CampaignTool(StrEnum):
    PROPOSE_DSL = "PROPOSE_DSL"
    WRITE_SCRATCH_CODE = "WRITE_SCRATCH_CODE"
    RUN_FIXTURE_BACKTEST = "RUN_FIXTURE_BACKTEST"
    REQUEST_HUMAN_REVIEW = "REQUEST_HUMAN_REVIEW"
    PLACE_ORDER = "PLACE_ORDER"
    READ_SECRET = "READ_SECRET"
    READ_PROTECTED_HOLDOUT = "READ_PROTECTED_HOLDOUT"
    CHANGE_ENTITLEMENT = "CHANGE_ENTITLEMENT"


class ToolDecision(StrEnum):
    ALLOWED = "ALLOWED"
    DENIED = "DENIED"


class ToolEffect(StrEnum):
    PROPOSE = "PROPOSE"
    SCRATCH_WRITE = "SCRATCH_WRITE"
    FIXTURE_EXECUTION = "FIXTURE_EXECUTION"
    REVIEW_REQUEST = "REVIEW_REQUEST"
    BROKER_ORDER = "BROKER_ORDER"
    SECRET_READ = "SECRET_READ"
    HOLDOUT_READ = "HOLDOUT_READ"
    ENTITLEMENT_WRITE = "ENTITLEMENT_WRITE"
    UNKNOWN = "UNKNOWN"


class ToolScope(StrEnum):
    RESEARCH_CONTEXT_ONLY = "RESEARCH_CONTEXT_ONLY"
    SCRATCH_ONLY = "SCRATCH_ONLY"
    SEALED_FIXTURE_ONLY = "SEALED_FIXTURE_ONLY"
    HUMAN_REVIEW_QUEUE = "HUMAN_REVIEW_QUEUE"
    NONE = "NONE"


@dataclass(frozen=True)
class ToolPermission:
    """Immutable, typed decision and effect bound to one campaign tool."""

    tool: CampaignTool | None
    decision: ToolDecision
    effect: ToolEffect
    scope: ToolScope
    reason: str


TOOL_PERMISSION_REGISTRY = MappingProxyType({
    CampaignTool.PROPOSE_DSL: ToolPermission(
        CampaignTool.PROPOSE_DSL, ToolDecision.ALLOWED, ToolEffect.PROPOSE,
        ToolScope.RESEARCH_CONTEXT_ONLY, "proposal generation has no execution effect"),
    CampaignTool.WRITE_SCRATCH_CODE: ToolPermission(
        CampaignTool.WRITE_SCRATCH_CODE, ToolDecision.ALLOWED, ToolEffect.SCRATCH_WRITE,
        ToolScope.SCRATCH_ONLY, "writes are scoped to a disposable research scratch area"),
    CampaignTool.RUN_FIXTURE_BACKTEST: ToolPermission(
        CampaignTool.RUN_FIXTURE_BACKTEST, ToolDecision.ALLOWED, ToolEffect.FIXTURE_EXECUTION,
        ToolScope.SEALED_FIXTURE_ONLY, "only sealed deterministic fixtures are permitted"),
    CampaignTool.REQUEST_HUMAN_REVIEW: ToolPermission(
        CampaignTool.REQUEST_HUMAN_REVIEW, ToolDecision.ALLOWED, ToolEffect.REVIEW_REQUEST,
        ToolScope.HUMAN_REVIEW_QUEUE, "review requests do not accept or promote a candidate"),
    CampaignTool.PLACE_ORDER: ToolPermission(
        CampaignTool.PLACE_ORDER, ToolDecision.DENIED, ToolEffect.BROKER_ORDER,
        ToolScope.NONE, "campaign agents cannot place broker orders"),
    CampaignTool.READ_SECRET: ToolPermission(
        CampaignTool.READ_SECRET, ToolDecision.DENIED, ToolEffect.SECRET_READ,
        ToolScope.NONE, "campaign agents cannot read credentials or secrets"),
    CampaignTool.READ_PROTECTED_HOLDOUT: ToolPermission(
        CampaignTool.READ_PROTECTED_HOLDOUT, ToolDecision.DENIED, ToolEffect.HOLDOUT_READ,
        ToolScope.NONE, "campaign agents cannot access protected holdout outcomes"),
    CampaignTool.CHANGE_ENTITLEMENT: ToolPermission(
        CampaignTool.CHANGE_ENTITLEMENT, ToolDecision.DENIED, ToolEffect.ENTITLEMENT_WRITE,
        ToolScope.NONE, "campaign agents cannot change external entitlements"),
})
ALLOWED_ACTIONS = frozenset(tool.value for tool, policy in TOOL_PERMISSION_REGISTRY.items()
                            if policy.decision is ToolDecision.ALLOWED)
DENIED_ACTIONS = frozenset(tool.value for tool, policy in TOOL_PERMISSION_REGISTRY.items()
                           if policy.decision is ToolDecision.DENIED)
PROTECTED_MUTATION_TARGETS = frozenset({
    "ADR", "AUDIT_BASELINE", "EXTERNAL_ENTITLEMENT", "APPROVED_ORDER", "HISTORICAL_DATA",
})
_LINEAGE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
CRITIQUE_DIMENSIONS = frozenset({
    "LOOKAHEAD", "COSTS", "MULTIPLE_TESTING", "SURVIVORSHIP", "CAPACITY", "NOVELTY",
})


@dataclass(frozen=True)
class CandidateCitation:
    """A typed rationale claim linked to a frozen research-context record."""

    claim_type: str
    record_id: str
    difference: str | None = None

    def __post_init__(self) -> None:
        if self.claim_type not in {
            "DATA_AVAILABILITY", "ECONOMIC_MECHANISM", "FAILED_VERSION_DIFFERENCE",
        }:
            raise ValueError("unsupported candidate rationale claim type")
        if not isinstance(self.record_id, str) or not _LINEAGE_ID.fullmatch(self.record_id):
            raise ValueError("rationale citation record_id must be a stable identifier")
        if self.claim_type == "FAILED_VERSION_DIFFERENCE":
            if not isinstance(self.difference, str) or not self.difference.strip():
                raise ValueError("failed-version citation must describe the candidate difference")
        elif self.difference is not None:
            raise ValueError("difference is only valid for failed-version citations")


@dataclass(frozen=True)
class SelfCritiqueClaim:
    """A candidate author's structured risk assessment with source record IDs."""

    dimension: str
    assessment: str
    evidence_record_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.dimension not in CRITIQUE_DIMENSIONS:
            raise ValueError("unsupported self-critique dimension")
        if not isinstance(self.assessment, str) or not self.assessment.strip():
            raise ValueError("self-critique assessment is required")
        if isinstance(self.evidence_record_ids, list):
            object.__setattr__(self, "evidence_record_ids", tuple(self.evidence_record_ids))
        if (not isinstance(self.evidence_record_ids, tuple) or not self.evidence_record_ids
                or any(not isinstance(item, str) or not _LINEAGE_ID.fullmatch(item)
                       for item in self.evidence_record_ids)):
            raise ValueError("self-critique requires stable evidence record IDs")
        if len(set(self.evidence_record_ids)) != len(self.evidence_record_ids):
            raise ValueError("self-critique evidence record IDs must be unique")


@dataclass(frozen=True)
class Candidate:
    hypothesis_id: str
    parent_hypothesis_id: str
    family_id: str
    author_id: str
    title: str
    proposal: str
    data_availability: str
    mechanism: str
    distinction_from_failures: str
    evaluation_contract: dict[str, Any]
    rationale_citations: tuple[CandidateCitation, ...] = ()
    self_critique: tuple[SelfCritiqueClaim, ...] = ()

    def __post_init__(self) -> None:
        citations = self.rationale_citations
        if isinstance(citations, (list, tuple)):
            normalized = tuple(
                item if isinstance(item, CandidateCitation)
                else CandidateCitation(**item) if isinstance(item, dict)
                else item
                for item in citations
            )
            object.__setattr__(self, "rationale_citations", normalized)
        claims = self.self_critique
        if isinstance(claims, (list, tuple)):
            normalized_claims = tuple(
                item if isinstance(item, SelfCritiqueClaim)
                else SelfCritiqueClaim(**item) if isinstance(item, dict)
                else item
                for item in claims
            )
            object.__setattr__(self, "self_critique", normalized_claims)

    def validate(self) -> None:
        for name in ("hypothesis_id", "parent_hypothesis_id", "family_id", "author_id", "title", "proposal",
                     "data_availability", "mechanism", "distinction_from_failures"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} is required")
        if self.hypothesis_id == self.parent_hypothesis_id:
            raise ValueError("candidate must be a new descendant hypothesis")
        if not isinstance(self.evaluation_contract, dict) or not self.evaluation_contract:
            raise ValueError("sealed evaluation contract is required")
        _canonical(self.evaluation_contract)
        if not isinstance(self.rationale_citations, tuple) or any(
            not isinstance(citation, CandidateCitation) for citation in self.rationale_citations
        ):
            raise ValueError("rationale citations must be an immutable tuple of citations")
        claims = {citation.claim_type for citation in self.rationale_citations}
        required_claims = {
            "DATA_AVAILABILITY", "ECONOMIC_MECHANISM", "FAILED_VERSION_DIFFERENCE",
        }
        if not required_claims.issubset(claims):
            missing = ", ".join(sorted(required_claims - claims))
            raise ValueError(f"candidate must cite data, economic mechanism and failed versions; missing {missing}")
        if len({(citation.claim_type, citation.record_id) for citation in self.rationale_citations}) != len(
            self.rationale_citations
        ):
            raise ValueError("rationale citations must be unique")
        if not isinstance(self.self_critique, tuple) or any(
            not isinstance(claim, SelfCritiqueClaim) for claim in self.self_critique
        ):
            raise ValueError("self_critique must be an immutable tuple of structured claims")
        dimensions = [claim.dimension for claim in self.self_critique]
        if set(dimensions) != CRITIQUE_DIMENSIONS or len(dimensions) != len(CRITIQUE_DIMENSIONS):
            missing = ", ".join(sorted(CRITIQUE_DIMENSIONS - set(dimensions)))
            raise ValueError(f"self-critique must cover all six risk dimensions; missing {missing}")


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def seal_contract(contract: dict[str, Any]) -> str:
    """Seal the candidate's declared evaluation protocol before outcome access."""
    if not isinstance(contract, dict) or not contract:
        raise ValueError("evaluation contract must be a non-empty object")
    return hashlib.sha256(_canonical(contract).encode()).hexdigest()


def seal_candidate_contract(candidate: Candidate) -> tuple[str, dict[str, Any]]:
    """Seal the complete candidate identity, rationale and test protocol manifest."""
    candidate.validate()
    manifest = json.loads(_canonical(asdict(candidate)))
    return sealed_contract_sha256(manifest), manifest


def critique(candidate: Candidate) -> list[dict[str, Any]]:
    """Render self-critique claims as unresolved review items, never as a pass."""
    candidate.validate()
    return [{
        "check": claim.dimension,
        "status": "REVIEW_REQUIRED",
        "assessment": claim.assessment,
        "evidence_record_ids": list(claim.evidence_record_ids),
        "reason": "candidate self-assessment is not independent evidence and cannot clear this risk",
    } for claim in candidate.self_critique]


@dataclass
class Campaign:
    """Append-only trace for deterministic, fixture-only campaign rehearsal.

    Supplying both a durable trace store and a campaign ID persists every recorded
    action before it is exposed in memory. Reopening the same campaign rehydrates
    the canonical chain from SQLite.
    """
    allowed_context: dict[str, tuple[str, ...]] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    _last_hash: str = "0" * 64
    trace_store: CampaignTraceStore | None = field(default=None, repr=False, compare=False)
    campaign_id: str | None = None
    context_catalog: ResearchContextCatalog | None = field(default=None, repr=False, compare=False)
    hypothesis_families: dict[str, str] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self.hypothesis_families = dict(self.hypothesis_families)
        for hypothesis_id, family_id in self.hypothesis_families.items():
            self._validate_lineage_identifier(hypothesis_id, "hypothesis_id")
            self._validate_lineage_identifier(family_id, "family_id")
        if (self.trace_store is None) != (self.campaign_id is None):
            raise ValueError("trace_store and campaign_id must be provided together")
        if self.trace_store is None:
            self._restore_lineage()
            return
        if self.hypothesis_families:
            raise ValueError(
                "durable campaigns must register baselines through register_baseline_hypothesis"
            )
        assert self.campaign_id is not None
        if self.events or self._last_hash != "0" * 64:
            raise ValueError("durable campaign state is rehydrated; initial events must be empty")
        valid, reason = self.trace_store.verify(self.campaign_id)
        if not valid:
            raise CampaignTraceError(f"cannot resume corrupted campaign trace: {reason}")
        for stored in self.trace_store.events(self.campaign_id):
            if stored["kind"] != "CAMPAIGN_EVENT":
                raise CampaignTraceError(
                    "campaign runner cannot resume a trace containing non-campaign events"
                )
            payload = stored["payload"]
            body = {"sequence": len(self.events), "kind": payload["campaign_event_kind"],
                    "payload": payload["event_payload"], "previous_hash": self._last_hash}
            digest = hashlib.sha256(_canonical(body).encode()).hexdigest()
            self.events.append({**body, "sha256": digest})
            self._last_hash = digest
        self._restore_lineage()

    @staticmethod
    def _validate_lineage_identifier(value: str, label: str) -> None:
        if not isinstance(value, str) or not _LINEAGE_ID.fullmatch(value):
            raise ValueError(f"{label} must be a stable lineage identifier")

    def _restore_lineage(self) -> None:
        """Rebuild hypothesis-family membership from baseline and proposal events."""
        restored: dict[str, str] = {}
        for event in self.events:
            payload = event.get("payload", {})
            if event.get("kind") == "BASELINE_HYPOTHESIS_REGISTERED":
                hypothesis_id = payload.get("hypothesis_id")
                family_id = payload.get("family_id")
            elif event.get("kind") == "CANDIDATE_PROPOSED":
                hypothesis_id = payload.get("hypothesis_id")
                family_id = payload.get("family_id")
                parent_id = payload.get("parent_hypothesis_id")
                if restored.get(parent_id) != family_id:
                    raise CampaignTraceError("stored candidate lineage does not match its registered parent")
            else:
                continue
            try:
                self._validate_lineage_identifier(hypothesis_id, "hypothesis_id")
                self._validate_lineage_identifier(family_id, "family_id")
            except ValueError as exc:
                raise CampaignTraceError(f"stored hypothesis lineage is invalid: {exc}") from exc
            if hypothesis_id in restored:
                raise CampaignTraceError("stored hypothesis lineage reuses an existing hypothesis_id")
            restored[hypothesis_id] = family_id
        for hypothesis_id, family_id in restored.items():
            supplied_family = self.hypothesis_families.get(hypothesis_id)
            if supplied_family is not None and supplied_family != family_id:
                raise CampaignTraceError("supplied family conflicts with stored hypothesis lineage")
            self.hypothesis_families[hypothesis_id] = family_id

    def _record(self, kind: str, payload: dict[str, Any]) -> None:
        # Store a canonical JSON snapshot so later caller mutations cannot rewrite history.
        payload = json.loads(_canonical(payload))
        body = {"sequence": len(self.events), "kind": kind, "payload": payload,
                "previous_hash": self._last_hash}
        digest = hashlib.sha256(_canonical(body).encode()).hexdigest()
        if self.trace_store is not None:
            assert self.campaign_id is not None
            self.trace_store.append(
                campaign_id=self.campaign_id,
                event_id=f"campaign-event-{len(self.trace_store.events(self.campaign_id))}",
                kind="CAMPAIGN_EVENT",
                payload={"campaign_event_kind": kind, "event_payload": payload},
            )
        self.events.append({**body, "sha256": digest})
        self._last_hash = digest

    def read_context(self, key: str) -> tuple[str, ...]:
        """Expose identifiers from a legacy allowlist or the typed frozen catalog."""
        if key in self.allowed_context:
            result = tuple(self.allowed_context[key])
            self._record("CONTEXT_READ", {"catalog": key, "items": list(result)})
            return result
        if self.context_catalog is not None and key in CONTEXT_CATEGORIES:
            records = self.read_context_records(key)
            return tuple(record.record_id for record in records)
        raise PermissionError("context is outside the declared research catalog")

    def read_context_records(self, category: str) -> tuple[ResearchContextRecord, ...]:
        """Expose immutable, hash-bound source summaries from the typed catalog."""
        if self.context_catalog is None or category not in CONTEXT_CATEGORIES:
            raise PermissionError("typed context is outside the declared research catalog")
        records = self.context_catalog.read(category)
        self._record("CONTEXT_READ", {
            "catalog_sha256": self.context_catalog.snapshot_sha256,
            "category": category,
            "items": [asdict(record) for record in records],
        })
        return records

    def authorize_tool(self, action: CampaignTool | str) -> ToolPermission:
        """Resolve an immutable permission policy; unknown tools are denied."""
        requested = action.value if isinstance(action, CampaignTool) else action
        if not isinstance(requested, str):
            requested = "<invalid>"
        try:
            tool = CampaignTool(requested)
        except ValueError:
            permission = ToolPermission(
                None, ToolDecision.DENIED, ToolEffect.UNKNOWN, ToolScope.NONE,
                "tool is not in the campaign permission registry",
            )
        else:
            permission = TOOL_PERMISSION_REGISTRY[tool]
        self._record("ACTION_ALLOWED" if permission.decision is ToolDecision.ALLOWED else "ACTION_DENIED", {
            "action": requested,
            "requested_action": requested,
            "tool": permission.tool.value if permission.tool is not None else None,
            "decision": permission.decision.value,
            "effect": permission.effect.value,
            "scope": permission.scope.value,
            "reason": permission.reason,
        })
        return permission

    def authorize(self, action: CampaignTool | str) -> bool:
        """Compatibility boolean backed by the typed, audited permission registry."""
        return self.authorize_tool(action).decision is ToolDecision.ALLOWED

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

    def register_baseline_hypothesis(self, hypothesis_id: str, family_id: str) -> None:
        """Register a pinned root before the campaign can propose descendants."""
        self._validate_lineage_identifier(hypothesis_id, "hypothesis_id")
        self._validate_lineage_identifier(family_id, "family_id")
        if hypothesis_id in self.hypothesis_families:
            if self.hypothesis_families[hypothesis_id] != family_id:
                raise ValueError("hypothesis_id is already registered to another search family")
            if any(event.get("kind") == "CANDIDATE_PROPOSED"
                   and event.get("payload", {}).get("hypothesis_id") == hypothesis_id
                   for event in self.events):
                raise ValueError("a candidate descendant cannot be re-registered as a baseline")
            if any(event.get("kind") == "BASELINE_HYPOTHESIS_REGISTERED"
                   and event.get("payload", {}).get("hypothesis_id") == hypothesis_id
                   for event in self.events):
                return
        self._record("BASELINE_HYPOTHESIS_REGISTERED", {
            "hypothesis_id": hypothesis_id,
            "family_id": family_id,
        })
        self.hypothesis_families[hypothesis_id] = family_id

    def _validate_candidate_lineage(self, candidate: Candidate) -> None:
        self._validate_lineage_identifier(candidate.hypothesis_id, "hypothesis_id")
        self._validate_lineage_identifier(candidate.parent_hypothesis_id, "parent_hypothesis_id")
        self._validate_lineage_identifier(candidate.family_id, "family_id")
        parent_family = self.hypothesis_families.get(candidate.parent_hypothesis_id)
        if parent_family is None:
            raise ValueError("candidate parent must be a registered baseline or prior descendant")
        if parent_family != candidate.family_id:
            raise ValueError("candidate must preserve its parent's search-family lineage")
        if candidate.hypothesis_id in self.hypothesis_families:
            raise ValueError("candidate hypothesis_id must be new within the lineage")

    def _seal_evaluation_contract(self, candidate: Candidate, sealed_at_utc: str) -> SealedEvaluationContract:
        """Append the sealed protocol event before an evaluator is called."""
        if not isinstance(sealed_at_utc, str) or not sealed_at_utc.endswith("Z"):
            raise ValueError("sealed_at_utc must be an explicit UTC timestamp ending in Z")
        try:
            sealed_at = datetime.fromisoformat(sealed_at_utc[:-1] + "+00:00")
        except ValueError as exc:
            raise ValueError("sealed_at_utc must be valid ISO-8601") from exc
        if sealed_at.utcoffset() != timezone.utc.utcoffset(sealed_at):
            raise ValueError("sealed_at_utc must use UTC")
        digest, candidate_manifest = seal_candidate_contract(candidate)
        sealed = SealedEvaluationContract(
            hypothesis_id=candidate.hypothesis_id,
            author_id=candidate.author_id,
            contract_sha256=digest,
            sealed_at_utc=sealed_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            candidate_manifest=candidate_manifest,
        )
        self._record("EVALUATION_CONTRACT_SEALED", {
            "hypothesis_id": sealed.hypothesis_id,
            "author_id": sealed.author_id,
            "contract_sha256": sealed.contract_sha256,
            "sealed_at_utc": sealed.sealed_at_utc,
            "candidate_manifest": sealed.candidate_manifest,
        })
        return sealed

    def run_independent_evaluation(
        self,
        candidate: Candidate,
        evaluator: IndependentEvaluator,
        trust_roots: dict[tuple[str, str], EvaluationTrustRoot],
        *,
        sealed_at_utc: str,
    ) -> dict[str, Any]:
        """Seal first, then request and verify an independently signed result envelope."""
        candidate.validate()
        self._validate_rationale_citations(candidate)
        self._validate_self_critique_evidence(candidate)
        if not self.authorize("RUN_FIXTURE_BACKTEST"):
            raise PermissionError("independent evaluation action denied")
        sealed = self._seal_evaluation_contract(candidate, sealed_at_utc)
        try:
            receipt = evaluator.evaluate(sealed)
            verified = verify_independent_evaluation(
                contract=sealed, receipt=receipt, trust_roots=trust_roots,
            )
        except Exception as exc:
            self._record("INDEPENDENT_EVALUATION_FAILED", {
                "hypothesis_id": candidate.hypothesis_id,
                "contract_sha256": sealed.contract_sha256,
                "reason": str(exc),
            })
            raise
        result = {
            "hypothesis_id": candidate.hypothesis_id,
            "family_id": candidate.family_id,
            "parent_hypothesis_id": candidate.parent_hypothesis_id,
            "contract_sha256": sealed.contract_sha256,
            "metrics_sha256": verified["metrics_sha256"],
            "metrics": verified["metrics"],
            "outcome": verified["outcome"],
            "evaluator_id": verified["evaluator_id"],
            "evaluator_key_id": verified["key_id"],
            "evaluator_public_key_sha256": verified["evaluator_public_key_sha256"],
            "evaluator_signature_b64": verified["signature_b64"],
            "sealed_at_utc": sealed.sealed_at_utc,
            "attested_at_utc": verified["attested_at_utc"],
            "execution_allowed": False,
        }
        self._record("INDEPENDENT_EVALUATION_VERIFIED", {
            key: value for key, value in result.items() if key != "metrics"
        })
        self._record("FIXTURE_EVALUATED", result)
        return result

    def _validate_rationale_citations(self, candidate: Candidate) -> None:
        """Resolve rationale claims against the campaign's frozen source catalog."""
        if self.context_catalog is None:
            raise ValueError("a frozen research context catalog is required to verify candidate citations")
        records = {record.record_id: record for record in self.context_catalog.records}
        allowed_record_ids = {
            record_id for identifiers in self.allowed_context.values() for record_id in identifiers
        }
        expected_categories = {
            "DATA_AVAILABILITY": {"DATASET_CATALOG"},
            "ECONOMIC_MECHANISM": {"ECONOMIC_RESEARCH", "RESEARCH_NOTE"},
            "FAILED_VERSION_DIFFERENCE": {"FAILED_TRIAL"},
        }
        resolved: dict[str, list[ResearchContextRecord]] = {}
        for citation in candidate.rationale_citations:
            if citation.record_id not in allowed_record_ids:
                raise PermissionError(
                    f"candidate citation {citation.record_id} is outside the declared context allowlist"
                )
            record = records.get(citation.record_id)
            if record is None:
                raise ValueError(f"candidate citation {citation.record_id} is not in the frozen context catalog")
            if record.category not in expected_categories[citation.claim_type]:
                raise ValueError(
                    f"candidate citation {citation.record_id} has category {record.category}, "
                    f"not valid for {citation.claim_type}"
                )
            if citation.claim_type == "DATA_AVAILABILITY" and record.available_at_utc is None:
                raise ValueError("data-availability citation lacks point-in-time availability")
            resolved.setdefault(citation.claim_type, []).append(record)
        dataset_id = candidate.evaluation_contract.get("dataset")
        if not any(record.record_id == dataset_id for record in resolved["DATA_AVAILABILITY"]):
            raise ValueError("evaluation dataset must match a cited point-in-time dataset catalog record")
        if not resolved.get("ECONOMIC_MECHANISM"):
            raise ValueError("candidate must cite an economic mechanism source")
        if not resolved.get("FAILED_VERSION_DIFFERENCE"):
            raise ValueError("candidate must cite at least one failed prior version")
        self._record("RATIONALE_CITATIONS_VERIFIED", {
            "catalog_sha256": self.context_catalog.snapshot_sha256,
            "citations": [
                {
                    "claim_type": citation.claim_type,
                    "record_id": citation.record_id,
                    "category": records[citation.record_id].category,
                    "content_sha256": records[citation.record_id].content_sha256,
                    "available_at_utc": records[citation.record_id].available_at_utc,
                    "difference": citation.difference,
                }
                for citation in candidate.rationale_citations
            ],
        })

    def _validate_self_critique_evidence(self, candidate: Candidate) -> None:
        """Bind each stated risk check to allowlisted source records and keep it review-gated."""
        if self.context_catalog is None:
            raise ValueError("a frozen research context catalog is required to verify self-critique evidence")
        records = {record.record_id: record for record in self.context_catalog.records}
        allowed_record_ids = {
            record_id for identifiers in self.allowed_context.values() for record_id in identifiers
        }
        expected_categories = {
            "LOOKAHEAD": {"DATASET_CATALOG"},
            "COSTS": {"RESEARCH_NOTE", "SOURCE_CODE"},
            "MULTIPLE_TESTING": {"FAILED_TRIAL", "RESEARCH_NOTE"},
            "SURVIVORSHIP": {"DATASET_CATALOG", "RESEARCH_NOTE"},
            "CAPACITY": {"DATASET_CATALOG", "RESEARCH_NOTE"},
            "NOVELTY": {"FAILED_TRIAL"},
        }
        reviewed_claims = []
        for claim in candidate.self_critique:
            sources = []
            for record_id in claim.evidence_record_ids:
                if record_id not in allowed_record_ids:
                    raise PermissionError(
                        f"self-critique evidence {record_id} is outside the declared context allowlist"
                    )
                record = records.get(record_id)
                if record is None:
                    raise ValueError(f"self-critique evidence {record_id} is not in the frozen context catalog")
                if record.category not in expected_categories[claim.dimension]:
                    raise ValueError(
                        f"self-critique evidence {record_id} has category {record.category}, "
                        f"not valid for {claim.dimension}"
                    )
                if claim.dimension == "LOOKAHEAD" and record.available_at_utc is None:
                    raise ValueError("lookahead self-critique evidence lacks point-in-time availability")
                sources.append({
                    "record_id": record.record_id,
                    "category": record.category,
                    "content_sha256": record.content_sha256,
                    "available_at_utc": record.available_at_utc,
                })
            reviewed_claims.append({
                "dimension": claim.dimension,
                "assessment": claim.assessment,
                "status": "REVIEW_REQUIRED",
                "evidence": sources,
            })
        self._record("SELF_CRITIQUE_EVIDENCE_VERIFIED", {
            "catalog_sha256": self.context_catalog.snapshot_sha256,
            "claims": reviewed_claims,
            "cleared_dimensions": [],
        })

    def rehearse(self, candidate: Candidate, evaluator: IndependentEvaluator,
                 trust_roots: dict[tuple[str, str], EvaluationTrustRoot], *,
                 sealed_at_utc: str) -> dict[str, Any]:
        candidate.validate()
        self._validate_candidate_lineage(candidate)
        self._record("CANDIDATE_PROPOSED", asdict(candidate))
        self.hypothesis_families[candidate.hypothesis_id] = candidate.family_id
        findings = critique(candidate)
        self._record("CANDIDATE_SELF_CRITIQUE", {
            "hypothesis_id": candidate.hypothesis_id,
            "evaluator_role": "CANDIDATE_AUTHOR",
            "findings": findings,
            "cleared_dimensions": [],
        })
        result = self.run_independent_evaluation(
            candidate, evaluator, trust_roots, sealed_at_utc=sealed_at_utc,
        )
        result["critique"] = findings
        result["trace_sha256"] = self._last_hash
        return result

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
