"""Read-only specialist agents and the Financial-Brain coordinator."""

from .contracts import (
    AgentContractError,
    AgentReport,
    AuditRequest,
    Auditor,
    EvaluationResult,
    Evaluator,
    EvidenceRef,
    ExperimentExecutor,
    ExperimentReceipt,
    ExperimentRequest,
    HypothesisGenerator,
    HypothesisProposal,
    OwnershipGate,
    PaperOperation,
    PaperOperator,
    PolicyDecision,
    PolicyRegistry,
    ResearchAgent,
    ResearchRequest,
    RiskGovernor,
    RiskRequest,
    RiskVerdict,
)
from .permissions import AgentPermissionError, WriteDomain, authorize_write, capabilities_for
from .gated_evaluator import GatedEvaluator
from .rejections import (
    RejectionCode,
    ResearchGateError,
    ResearchGateInputs,
    ResearchGateResult,
    evaluate_research_gate,
)
from .runtime_budget import ResearchRuntimeBudget, ResearchRuntimeLimits, RuntimeBudgetError
from .reports import ExperimentReport, ExperimentReportError, ValidationEvidence
from .experiment_contracts import (
    DataContract,
    ExperimentContractBundle,
    ExperimentContractError,
    ProtocolContract,
    RewardContract,
)
from .reproducibility import (
    ReproducibilityError,
    ReproducibilityReport,
    SeedAssignment,
    SeedRegister,
    SeedRunEvidence,
)

__all__ = [
    "AgentContractError", "AgentReport", "AuditRequest", "Auditor", "EvaluationResult",
    "Evaluator", "EvidenceRef", "ExperimentExecutor", "ExperimentReceipt", "ExperimentRequest",
    "HypothesisGenerator", "HypothesisProposal", "PaperOperation", "PaperOperator",
    "OwnershipGate",
    "PolicyDecision",
    "PolicyRegistry", "ResearchAgent", "ResearchRequest", "RiskGovernor", "RiskRequest",
    "AgentPermissionError", "WriteDomain", "authorize_write", "capabilities_for",
    "GatedEvaluator",
    "RejectionCode", "ResearchGateError", "ResearchGateInputs", "ResearchGateResult",
    "evaluate_research_gate",
    "ResearchRuntimeBudget", "ResearchRuntimeLimits", "RuntimeBudgetError",
    "ExperimentReport", "ExperimentReportError", "ValidationEvidence",
    "DataContract", "RewardContract", "ProtocolContract", "ExperimentContractBundle",
    "ExperimentContractError",
    "ReproducibilityError", "ReproducibilityReport", "SeedAssignment", "SeedRegister",
    "SeedRunEvidence",
    "RiskVerdict",
]
