from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Literal, Mapping, Protocol, runtime_checkable

from ..learning.policy_registry import PolicyArtifact

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
Recommendation = Literal["PROPOSE", "WATCH", "NO_TRADE", "EXIT_PROPOSAL"]
AgentStatus = Literal["PASS", "BLOCK", "REVIEW", "ABSTAIN", "WATCH"]
ExperimentStatus = Literal["COMPLETED", "FAILED", "INCOMPLETE", "REJECTED"]
EvaluationStatus = Literal["PASS", "FAIL", "INCONCLUSIVE", "BLOCKED"]


class AgentContractError(ValueError):
    """An agent request or returned record violates its typed boundary."""


def _aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise AgentContractError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _identity(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value.strip() != value:
        raise AgentContractError(f"{field} is required")
    return value


def _sha(value: str, field: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise AgentContractError(f"{field} must be a lowercase SHA-256")
    return value


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    evidence_id: str
    sha256: str
    available_at_utc: datetime
    source_id: str

    def __post_init__(self) -> None:
        _identity(self.evidence_id, "evidence_id")
        _identity(self.source_id, "source_id")
        _sha(self.sha256, "sha256")
        object.__setattr__(self, "available_at_utc", _aware(self.available_at_utc, "available_at_utc"))


@dataclass(frozen=True, slots=True)
class ResearchRequest:
    request_id: str
    as_of_utc: datetime
    market: str
    universe_ids: tuple[str, ...]
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self) -> None:
        _identity(self.request_id, "request_id")
        _identity(self.market, "market")
        object.__setattr__(self, "as_of_utc", _aware(self.as_of_utc, "as_of_utc"))
        if (not isinstance(self.universe_ids, tuple) or not self.universe_ids
                or any(not isinstance(value, str) for value in self.universe_ids)
                or len(set(self.universe_ids)) != len(self.universe_ids)
                or any(not isinstance(value, str) or not value.strip() for value in self.universe_ids)):
            raise AgentContractError("universe_ids must be nonempty and unique")
        if not isinstance(self.evidence, tuple) or any(not isinstance(item, EvidenceRef) for item in self.evidence):
            raise AgentContractError("evidence must be a tuple of EvidenceRef records")
        if any(item.available_at_utc > self.as_of_utc for item in self.evidence):
            raise AgentContractError("research evidence was unavailable at request as_of")


@dataclass(frozen=True, slots=True)
class AgentReport:
    agent_id: str
    status: AgentStatus
    reason_codes: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    available_at_utc: datetime

    def __post_init__(self) -> None:
        _identity(self.agent_id, "agent_id")
        if self.status not in {"PASS", "BLOCK", "REVIEW", "ABSTAIN", "WATCH"}:
            raise AgentContractError("unsupported agent status")
        object.__setattr__(self, "available_at_utc", _aware(self.available_at_utc, "available_at_utc"))
        if (not isinstance(self.reason_codes, tuple) or not isinstance(self.evidence_ids, tuple)
                or any(not isinstance(item, str) or not item.strip()
                       for item in (*self.reason_codes, *self.evidence_ids))):
            raise AgentContractError("agent reason and evidence IDs must be nonempty strings")


@dataclass(frozen=True, slots=True)
class HypothesisProposal:
    hypothesis_id: str
    mechanism: str
    market: str
    horizon: str
    falsification: tuple[str, ...]
    supporting_evidence: tuple[EvidenceRef, ...]

    def __post_init__(self) -> None:
        for field in ("hypothesis_id", "mechanism", "market", "horizon"):
            _identity(getattr(self, field), field)
        if (not isinstance(self.falsification, tuple) or not self.falsification
                or any(not isinstance(item, str) or not item.strip() for item in self.falsification)):
            raise AgentContractError("hypotheses require explicit falsification conditions")
        if (not isinstance(self.supporting_evidence, tuple)
                or any(not isinstance(item, EvidenceRef) for item in self.supporting_evidence)):
            raise AgentContractError("supporting_evidence must contain EvidenceRef records")


@dataclass(frozen=True, slots=True)
class ExperimentRequest:
    trial_id: str
    hypothesis_id: str
    dataset_sha256: str
    feature_schema_sha256: str
    cost_model_sha256: str
    requested_at_utc: datetime

    def __post_init__(self) -> None:
        _identity(self.trial_id, "trial_id")
        _identity(self.hypothesis_id, "hypothesis_id")
        for field in ("dataset_sha256", "feature_schema_sha256", "cost_model_sha256"):
            _sha(getattr(self, field), field)
        object.__setattr__(self, "requested_at_utc", _aware(self.requested_at_utc, "requested_at_utc"))


@dataclass(frozen=True, slots=True)
class ExperimentReceipt:
    trial_id: str
    run_id: str
    status: ExperimentStatus
    artifact_sha256: str
    started_at_utc: datetime
    completed_at_utc: datetime

    def __post_init__(self) -> None:
        _identity(self.trial_id, "trial_id")
        _identity(self.run_id, "run_id")
        if self.status not in {"COMPLETED", "FAILED", "INCOMPLETE", "REJECTED"}:
            raise AgentContractError("unsupported experiment status")
        _sha(self.artifact_sha256, "artifact_sha256")
        start = _aware(self.started_at_utc, "started_at_utc")
        end = _aware(self.completed_at_utc, "completed_at_utc")
        if end < start:
            raise AgentContractError("experiment completion precedes start")
        object.__setattr__(self, "started_at_utc", start)
        object.__setattr__(self, "completed_at_utc", end)


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    trial_id: str
    status: EvaluationStatus
    evidence_sha256: str
    reason_codes: tuple[str, ...]
    evaluated_at_utc: datetime

    def __post_init__(self) -> None:
        _identity(self.trial_id, "trial_id")
        if self.status not in {"PASS", "FAIL", "INCONCLUSIVE", "BLOCKED"}:
            raise AgentContractError("unsupported evaluation status")
        _sha(self.evidence_sha256, "evidence_sha256")
        object.__setattr__(self, "evaluated_at_utc", _aware(self.evaluated_at_utc, "evaluated_at_utc"))
        if (not isinstance(self.reason_codes, tuple)
                or any(not isinstance(item, str) or not item.strip() for item in self.reason_codes)):
            raise AgentContractError("evaluation reason codes cannot be empty")


@dataclass(frozen=True, slots=True)
class RiskRequest:
    decision_id: str
    candidate_sha256: str
    portfolio_sha256: str
    requested_at_utc: datetime

    def __post_init__(self) -> None:
        _identity(self.decision_id, "decision_id")
        _sha(self.candidate_sha256, "candidate_sha256")
        _sha(self.portfolio_sha256, "portfolio_sha256")
        object.__setattr__(self, "requested_at_utc", _aware(self.requested_at_utc, "requested_at_utc"))


@dataclass(frozen=True, slots=True)
class RiskVerdict:
    decision_id: str
    allowed: bool
    reason_codes: tuple[str, ...]
    policy_sha256: str
    assessed_at_utc: datetime

    def __post_init__(self) -> None:
        _identity(self.decision_id, "decision_id")
        if type(self.allowed) is not bool:
            raise AgentContractError("risk verdict must contain an explicit boolean")
        _sha(self.policy_sha256, "policy_sha256")
        object.__setattr__(self, "assessed_at_utc", _aware(self.assessed_at_utc, "assessed_at_utc"))
        if not isinstance(self.reason_codes, tuple) or any(
            not isinstance(item, str) or not item.strip() for item in self.reason_codes
        ):
            raise AgentContractError("risk reason codes must be nonempty strings")
        if not self.allowed and not self.reason_codes:
            raise AgentContractError("risk rejection requires reason codes")


@dataclass(frozen=True, slots=True)
class OwnershipGate:
    owner_id: str
    eligible: bool
    evidence_sha256: str
    reason_codes: tuple[str, ...]

    def __post_init__(self) -> None:
        _identity(self.owner_id, "owner_id")
        if not isinstance(self.eligible, bool):
            raise AgentContractError("ownership eligibility must be an explicit boolean")
        _sha(self.evidence_sha256, "ownership evidence_sha256")
        if (not isinstance(self.reason_codes, tuple)
                or any(not isinstance(code, str) or not code.strip() for code in self.reason_codes)):
            raise AgentContractError("ownership reason codes must be nonempty strings")
        if not self.eligible and not self.reason_codes:
            raise AgentContractError("blocked ownership gate requires reason codes")


@dataclass(frozen=True, slots=True)
class PaperOperation:
    decision_id: str
    recommendation: Recommendation
    evidence_sha256: str
    created_at_utc: datetime
    ownership_gate: OwnershipGate

    def __post_init__(self) -> None:
        _identity(self.decision_id, "decision_id")
        if self.recommendation not in {"PROPOSE", "WATCH", "NO_TRADE", "EXIT_PROPOSAL"}:
            raise AgentContractError("unsupported paper recommendation")
        _sha(self.evidence_sha256, "evidence_sha256")
        object.__setattr__(self, "created_at_utc", _aware(self.created_at_utc, "created_at_utc"))
        if not isinstance(self.ownership_gate, OwnershipGate):
            raise AgentContractError("paper operations require a typed ownership gate")

    @property
    def eligible_for_paper_intent(self) -> bool:
        """Only an ownership-approved PROPOSE or EXIT_PROPOSAL is actionable."""
        return self.ownership_gate.eligible and self.recommendation in {"PROPOSE", "EXIT_PROPOSAL"}


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    policy_id: str
    instrument_id: str
    recommendation: Recommendation
    action_probabilities: Mapping[str, float]
    expected_net_excess_bps: float
    uncertainty_bps: float
    capacity_notional_inr: float
    risk_budget_inr: float
    provenance: tuple[EvidenceRef, ...]
    available_at_utc: datetime

    def __post_init__(self) -> None:
        _identity(self.policy_id, "policy_id")
        _identity(self.instrument_id, "instrument_id")
        if self.recommendation not in {"PROPOSE", "WATCH", "NO_TRADE", "EXIT_PROPOSAL"}:
            raise AgentContractError("unsupported policy recommendation")
        metrics = (self.expected_net_excess_bps, self.uncertainty_bps,
                   self.capacity_notional_inr, self.risk_budget_inr)
        if any(not isinstance(value, (int, float)) or not math.isfinite(value) for value in metrics):
            raise AgentContractError("policy decision metrics must be finite numbers")
        if self.uncertainty_bps < 0 or self.capacity_notional_inr < 0 or self.risk_budget_inr < 0:
            raise AgentContractError("uncertainty, capacity, and risk budget cannot be negative")
        if not isinstance(self.action_probabilities, Mapping) or not self.action_probabilities:
            raise AgentContractError("action probabilities are required")
        probabilities = dict(self.action_probabilities)
        if any(not isinstance(action, str) or not action.strip() for action in probabilities):
            raise AgentContractError("probability action names must be nonempty strings")
        if any(not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or value > 1
               for value in probabilities.values()):
            raise AgentContractError("action probabilities must be finite values in [0, 1]")
        if not math.isclose(sum(probabilities.values()), 1.0, rel_tol=0.0, abs_tol=1e-9):
            raise AgentContractError("action probabilities must sum to one")
        object.__setattr__(self, "action_probabilities", MappingProxyType(dict(sorted(probabilities.items()))))
        if (not isinstance(self.provenance, tuple) or not self.provenance
                or any(not isinstance(item, EvidenceRef) for item in self.provenance)):
            raise AgentContractError("policy decision requires typed provenance")
        available = _aware(self.available_at_utc, "available_at_utc")
        if any(item.available_at_utc > available for item in self.provenance):
            raise AgentContractError("policy decision predates its evidence availability")
        object.__setattr__(self, "available_at_utc", available)


@dataclass(frozen=True, slots=True)
class AuditRequest:
    subject_id: str
    evidence: tuple[EvidenceRef, ...]
    requested_at_utc: datetime

    def __post_init__(self) -> None:
        _identity(self.subject_id, "subject_id")
        object.__setattr__(self, "requested_at_utc", _aware(self.requested_at_utc, "requested_at_utc"))
        if not isinstance(self.evidence, tuple) or any(not isinstance(item, EvidenceRef) for item in self.evidence):
            raise AgentContractError("audit evidence must be a tuple of EvidenceRef records")


@runtime_checkable
class ResearchAgent(Protocol):
    def review(self, request: ResearchRequest) -> AgentReport: ...


@runtime_checkable
class HypothesisGenerator(Protocol):
    def generate(self, request: ResearchRequest, *, limit: int) -> tuple[HypothesisProposal, ...]: ...


@runtime_checkable
class ExperimentExecutor(Protocol):
    def execute(self, request: ExperimentRequest) -> ExperimentReceipt: ...


@runtime_checkable
class Evaluator(Protocol):
    def evaluate(self, request: ExperimentRequest, receipt: ExperimentReceipt) -> EvaluationResult: ...


@runtime_checkable
class PolicyRegistry(Protocol):
    def register(self, artifact: PolicyArtifact, *, event_id: str, actor_id: str, reason: str,
                 actor_type: str, evidence_sha256: str, occurred_at: datetime) -> bool: ...

    def transition(self, policy_id: str, *, status: str, event_id: str, actor_id: str, reason: str,
                   actor_type: str, evidence_sha256: str, occurred_at: datetime,
                   approval_sha256: str | None = None) -> bool: ...

    def status(self, policy_id: str) -> str: ...

    def artifact(self, policy_id: str) -> dict[str, object]: ...

    def verify(self) -> bool: ...


@runtime_checkable
class RiskGovernor(Protocol):
    def assess(self, request: RiskRequest) -> RiskVerdict: ...


@runtime_checkable
class PaperOperator(Protocol):
    """Paper-only interface: records proposals/decisions and cannot place broker orders."""

    def record(self, operation: PaperOperation) -> str: ...


@runtime_checkable
class Auditor(Protocol):
    def audit(self, request: AuditRequest) -> AgentReport: ...
