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
    )


def test_idea_proposal_covers_mechanism_return_source_features_capacity_desk_and_falsifier():
    proposal = _proposal()
    validate_idea_proposal(proposal, _grammar())
    assert proposal.anticipated_return_source is EconomicHypothesisCategory.BEHAVIORAL_DELAY
    assert proposal.feature_availability[0].feature_id == "close"
    assert proposal.estimated_capacity.maximum_notional_inr == 1_000_000.0
    assert proposal.relevant_desk is ResearchDesk.SWING
    assert proposal.proposed_falsification.net_of_costs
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


def test_proposal_rejects_unfalsifiable_after_costs_plan_and_bad_capacity():
    proposal = _proposal()
    with pytest.raises(IdeaProposalError, match="net of declared costs"):
        replace(proposal, proposed_falsification=replace(proposal.proposed_falsification, net_of_costs=False))
    with pytest.raises(IdeaProposalError, match="capacity participation"):
        replace(proposal, estimated_capacity=replace(proposal.estimated_capacity,
                                                     expected_daily_participation=1.5))
