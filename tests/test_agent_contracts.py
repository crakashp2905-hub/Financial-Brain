from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.agents.contracts import (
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
)
from financial_brain.learning.policy_registry import PolicyRegistry as SQLitePolicyRegistry

NOW = datetime(2026, 11, 28, 10, tzinfo=timezone.utc)
H = "a" * 64


class StructuralAgentSuite:
    def review(self, request):
        return None

    def generate(self, request, *, limit):
        return ()

    def execute(self, request):
        return None

    def evaluate(self, request, receipt):
        return None

    def register(self, artifact, **kwargs):
        return True

    def transition(self, policy_id, **kwargs):
        return True

    def status(self, policy_id):
        return "CANDIDATE"

    def artifact(self, policy_id):
        return {}

    def verify(self):
        return True

    def assess(self, request):
        return None

    def record(self, operation):
        return "paper-only"

    def audit(self, request):
        return None


def test_all_eight_agent_interfaces_are_runtime_checkable_protocols():
    implementation = StructuralAgentSuite()
    for contract in (ResearchAgent, HypothesisGenerator, ExperimentExecutor, Evaluator,
                     PolicyRegistry, RiskGovernor, PaperOperator, Auditor):
        assert isinstance(implementation, contract)


def test_existing_durable_policy_registry_implements_the_agent_registry_contract(tmp_path):
    registry = SQLitePolicyRegistry(tmp_path / "policy-registry.sqlite")
    try:
        assert isinstance(registry, PolicyRegistry)
    finally:
        registry.close()


def test_research_request_rejects_evidence_unavailable_at_asof():
    source = EvidenceRef("quote-1", H, NOW + timedelta(seconds=1), "kite")
    with pytest.raises(AgentContractError, match="unavailable at request as_of"):
        ResearchRequest("research-1", NOW, "NSE", ("NSE:INFY",), (source,))


def test_research_request_requires_aware_clock_and_unique_universe():
    with pytest.raises(AgentContractError, match="timezone-aware"):
        ResearchRequest("research-1", datetime(2026, 11, 28, 10), "NSE", ("NSE:INFY",), ())
    with pytest.raises(AgentContractError, match="nonempty and unique"):
        ResearchRequest("research-1", NOW, "NSE", ("NSE:INFY", "NSE:INFY"), ())


def test_hypothesis_requires_falsification_and_versioned_evidence():
    source = EvidenceRef("filing-1", H, NOW, "exchange-filing")
    with pytest.raises(AgentContractError, match="falsification"):
        HypothesisProposal("h1", "earnings drift", "NSE", "10d", (), (source,))
    proposal = HypothesisProposal("h1", "earnings drift", "NSE", "10d",
                                  ("net-alpha-not-positive",), (source,))
    assert proposal.supporting_evidence == (source,)


def test_experiment_and_evaluation_require_frozen_artifact_hashes():
    trial = ExperimentRequest("trial-1", "h1", H, H, H, NOW)
    receipt = ExperimentReceipt("trial-1", "run-1", "COMPLETED", H, NOW, NOW + timedelta(seconds=3))
    result = EvaluationResult("trial-1", "INCONCLUSIVE", H, ("SAMPLE_TOO_SMALL",), NOW + timedelta(minutes=1))
    assert (trial.trial_id, receipt.status, result.status) == ("trial-1", "COMPLETED", "INCONCLUSIVE")
    with pytest.raises(AgentContractError, match="precedes start"):
        ExperimentReceipt("trial-1", "run-2", "COMPLETED", H, NOW, NOW - timedelta(seconds=1))


def test_agent_reports_and_audit_requests_keep_evidence_references_typed():
    evidence = EvidenceRef("run-report", H, NOW, "research-store")
    report = AgentReport("evaluator-1", "REVIEW", ("HUMAN_REVIEW_REQUIRED",), ("run-report",), NOW)
    audit = AuditRequest("trial-1", (evidence,), NOW)
    assert report.evidence_ids == ("run-report",)
    assert audit.evidence == (evidence,)


def test_paper_operation_cannot_encode_live_order_recommendations():
    gate = OwnershipGate("paper-book-owner", True, H, ())
    with pytest.raises(AgentContractError, match="unsupported paper recommendation"):
        PaperOperation("decision-1", "LIVE_BUY", H, NOW, gate)  # type: ignore[arg-type]
    assert PaperOperation("decision-1", "PROPOSE", H, NOW, gate).recommendation == "PROPOSE"


@pytest.mark.parametrize("recommendation", ["PROPOSE", "WATCH", "NO_TRADE", "EXIT_PROPOSAL"])
def test_paper_operation_intent_requires_ownership_gate_and_proposal_action(recommendation):
    eligible = OwnershipGate("paper-book-owner", True, H, ())
    blocked = OwnershipGate("paper-book-owner", False, H, ("ACCOUNT_NOT_OWNED",))
    assert PaperOperation("decision-1", recommendation, H, NOW, eligible).eligible_for_paper_intent is (
        recommendation in {"PROPOSE", "EXIT_PROPOSAL"}
    )
    assert not PaperOperation("decision-2", recommendation, H, NOW, blocked).eligible_for_paper_intent


def test_paper_operation_requires_a_reasoned_ownership_decision():
    with pytest.raises(AgentContractError, match="blocked ownership gate requires reason codes"):
        OwnershipGate("paper-book-owner", False, H, ())
    with pytest.raises(AgentContractError, match="typed ownership gate"):
        PaperOperation("decision-1", "PROPOSE", H, NOW, None)  # type: ignore[arg-type]


def _policy_decision(**overrides):
    values = {
        "policy_id": "policy-1",
        "instrument_id": "NSE:INFY",
        "recommendation": "PROPOSE",
        "action_probabilities": {"NO_TRADE": 0.2, "PROPOSE": 0.8},
        "expected_net_excess_bps": 12.5,
        "uncertainty_bps": 4.0,
        "capacity_notional_inr": 250_000,
        "risk_budget_inr": 5_000,
        "provenance": (EvidenceRef("eval-1", H, NOW, "research-store"),),
        "available_at_utc": NOW,
    }
    values.update(overrides)
    return PolicyDecision(**values)


def test_policy_decision_validates_and_freezes_probabilities_and_point_in_time_evidence():
    decision = _policy_decision()
    assert decision.action_probabilities == {"NO_TRADE": 0.2, "PROPOSE": 0.8}
    with pytest.raises(TypeError):
        decision.action_probabilities["PROPOSE"] = 0.1
    with pytest.raises(AgentContractError, match="predates its evidence"):
        _policy_decision(available_at_utc=NOW - timedelta(seconds=1))


@pytest.mark.parametrize("probabilities", [
    {}, {"PROPOSE": 0.8}, {"PROPOSE": -0.1, "NO_TRADE": 1.1},
    {"PROPOSE": float("nan"), "NO_TRADE": 0.0},
])
def test_policy_decision_rejects_invalid_probability_distributions(probabilities):
    with pytest.raises(AgentContractError):
        _policy_decision(action_probabilities=probabilities)


@pytest.mark.parametrize("field", ["uncertainty_bps", "capacity_notional_inr", "risk_budget_inr"])
def test_policy_decision_rejects_negative_uncertainty_capacity_or_risk(field):
    with pytest.raises(AgentContractError, match="cannot be negative"):
        _policy_decision(**{field: -1})
