from dataclasses import replace
from datetime import UTC, datetime

import pytest

from financial_brain.research.strategy_grammar import EconomicHypothesisCategory
from financial_brain.research.strategy_idea_proposal import (
    AvailabilityClock,
    AvailabilityStatus,
    CapacityEstimate,
    FeatureAvailability,
    FalsificationComparison,
    FalsificationPlan,
    IdeaProposal,
    IdeaProposalError,
    ProposalMaterial,
    ProposalMaterialKind,
    ResearchDesk,
    validate_idea_proposal,
)
from test_strategy_grammar import _grammar


def _proposal():
    grammar = _grammar()
    hypothesis = grammar.economic_hypotheses[0]
    return IdeaProposal(
        "idea-nse-momentum-1", hypothesis.hypothesis_id, hypothesis.mechanism_statement,
        EconomicHypothesisCategory.BEHAVIORAL_DELAY,
        (FeatureAvailability("close", "cash-equity-eod", "1d", AvailabilityStatus.AVAILABLE,
                             AvailabilityClock.BAR_END_TIME, 60.0, 120.0, "a" * 64),),
        CapacityEstimate(1_000_000.0, 0.01, grammar.forecast_horizon_bars,
                         "prior 60-session median traded value", "b" * 64),
        ResearchDesk.SWING,
        FalsificationPlan(hypothesis.falsifying_test, "net_return_after_costs",
                          FalsificationComparison.LTE, 0.0, 60, True, "c" * 64),
        datetime(2025, 1, 1, tzinfo=UTC),
        (ProposalMaterial("candidate-1", ProposalMaterialKind.SELF_GENERATED_CANDIDATE,
                          grammar.sha256()),
         ProposalMaterial("literature-note-1", ProposalMaterialKind.LITERATURE_NOTE,
                          "d" * 64, "Author (2024), point-in-time momentum study")),
    )


def test_idea_proposal_covers_mechanism_return_source_features_capacity_desk_and_falsifier():
    proposal = _proposal()
    validate_idea_proposal(proposal, _grammar())
    assert proposal.anticipated_return_source is EconomicHypothesisCategory.BEHAVIORAL_DELAY
    assert proposal.feature_availability[0].feature_id == "close"
    assert proposal.estimated_capacity.maximum_notional_inr == 1_000_000.0
    assert proposal.relevant_desk is ResearchDesk.SWING
    assert proposal.proposed_falsification.net_of_costs
    assert {row.kind for row in proposal.proposal_materials} == {
        ProposalMaterialKind.SELF_GENERATED_CANDIDATE, ProposalMaterialKind.LITERATURE_NOTE,
    }
    assert all(row.body()["evidence_role"] == "PROPOSAL_ONLY" for row in proposal.proposal_materials)
    assert proposal.body()["return_evidence"] == "NOT_PROVIDED_BY_PROPOSAL_MATERIALS"
    assert len(proposal.sha256()) == 64


def test_proposal_must_match_dsl_hypothesis_and_cover_every_raw_input():
    grammar = _grammar()
    with pytest.raises(IdeaProposalError, match="mechanism differs"):
        validate_idea_proposal(replace(_proposal(), mechanism="different mechanism"), grammar)
    with pytest.raises(IdeaProposalError, match="omits availability"):
        validate_idea_proposal(replace(_proposal(), feature_availability=(
            replace(_proposal().feature_availability[0], feature_id="volume"),
        )), grammar)
    with pytest.raises(IdeaProposalError, match="anticipated return source differs"):
        validate_idea_proposal(replace(_proposal(),
                                       anticipated_return_source=EconomicHypothesisCategory.LIQUIDITY), grammar)
    candidate = _proposal().proposal_materials[0]
    with pytest.raises(IdeaProposalError, match="hash differs"):
        validate_idea_proposal(replace(_proposal(), proposal_materials=(
            replace(candidate, content_sha256="e" * 64), *_proposal().proposal_materials[1:],
        )), grammar)


def test_literature_notes_cannot_be_reclassified_as_return_evidence():
    from financial_brain.research.strategy_idea_proposal import validate_proposal_only_materials

    proposal = _proposal()
    body = proposal.body()
    body["proposal_materials"][1]["evidence_role"] = "RETURN_EVIDENCE"
    with pytest.raises(IdeaProposalError, match="proposal-only"):
        validate_proposal_only_materials(body)
    body = proposal.body()
    body["return_evidence"] = "ESTABLISHED_BY_LITERATURE"
    with pytest.raises(IdeaProposalError, match="cannot provide evidence"):
        validate_proposal_only_materials(body)


def test_proposal_rejects_unfalsifiable_after_costs_plan_and_bad_capacity():
    proposal = _proposal()
    with pytest.raises(IdeaProposalError, match="net of declared costs"):
        replace(proposal, proposed_falsification=replace(proposal.proposed_falsification, net_of_costs=False))
    with pytest.raises(IdeaProposalError, match="capacity participation"):
        replace(proposal, estimated_capacity=replace(proposal.estimated_capacity,
                                                     expected_daily_participation=1.5))
