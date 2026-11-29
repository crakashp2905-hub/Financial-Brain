from __future__ import annotations

import pytest

from financial_brain.agents.research_campaign import (
    CampaignTool,
    Campaign,
    Candidate,
    ToolDecision,
    ToolEffect,
    ToolScope,
    TOOL_PERMISSION_REGISTRY,
    critique,
    seal_contract,
)
from financial_brain.agents.campaign_trace import CampaignTraceStore


def candidate() -> Candidate:
    return Candidate(
        hypothesis_id="hyp-child-2",
        parent_hypothesis_id="hyp-parent-1",
        family_id="momentum-family",
        title="Fixture momentum variant",
        proposal="Timestamp point-in-time signal with fees and slippage; test trial family, universe and capacity; differs from prior failed baseline.",
        data_availability="Point-in-time availability timestamps are required.",
        mechanism="Momentum persistence after costs and market impact.",
        distinction_from_failures="Different from prior failed baseline by holding horizon.",
        evaluation_contract={"dataset": "fixture-v1", "cost_model": "fees-slippage-v1", "split": "fixed"},
    )


def test_fixture_campaign_is_deterministic_and_traceable() -> None:
    c = candidate()
    campaign = Campaign(allowed_context={"catalog": ("fixture-v1", "failed-hyp-0")})
    assert campaign.read_context("catalog") == ("fixture-v1", "failed-hyp-0")
    campaign.register_baseline_hypothesis("hyp-parent-1", "momentum-family")
    result = campaign.rehearse(c, {
        "contract_sha256": seal_contract(c.evaluation_contract),
        "metrics": {"net_return": -0.01, "drawdown": 0.04},
        "outcome": "NO_EDGE_FOUND",
    })
    assert result["outcome"] == "NO_EDGE_FOUND"
    assert result["execution_allowed"] is False
    assert result["hypothesis_id"] != result["parent_hypothesis_id"]
    assert result["critique"] == []
    assert campaign.verify_trace()


def test_no_live_or_unlisted_action_is_authorized() -> None:
    campaign = Campaign()
    assert not campaign.authorize("PLACE_ORDER")
    assert not campaign.authorize("READ_SECRET")
    assert not campaign.authorize("DELETE_AUDIT")
    assert campaign.verify_trace()


def test_typed_tool_permissions_are_immutable_scoped_and_fail_closed() -> None:
    campaign = Campaign()
    fixture = campaign.authorize_tool(CampaignTool.RUN_FIXTURE_BACKTEST)
    assert fixture.tool is CampaignTool.RUN_FIXTURE_BACKTEST
    assert fixture.decision is ToolDecision.ALLOWED
    assert fixture.effect is ToolEffect.FIXTURE_EXECUTION
    assert fixture.scope is ToolScope.SEALED_FIXTURE_ONLY

    order = campaign.authorize_tool(CampaignTool.PLACE_ORDER)
    assert order.decision is ToolDecision.DENIED
    assert order.scope is ToolScope.NONE
    assert not campaign.authorize("DELETE_AUDIT")
    assert campaign.events[-1]["payload"]["effect"] == ToolEffect.UNKNOWN.value
    assert campaign.events[-1]["payload"]["scope"] == ToolScope.NONE.value
    assert campaign.events[-1]["payload"]["decision"] == ToolDecision.DENIED.value
    assert [event["kind"] for event in campaign.events] == [
        "ACTION_ALLOWED", "ACTION_DENIED", "ACTION_DENIED"
    ]
    assert campaign.verify_trace()

    with pytest.raises((AttributeError, TypeError)):
        TOOL_PERMISSION_REGISTRY[CampaignTool.PLACE_ORDER] = fixture  # type: ignore[index]
    with pytest.raises((AttributeError, TypeError)):
        fixture.scope = ToolScope.NONE  # type: ignore[misc]


def test_mutation_policy_denies_protected_and_unknown_targets_but_scopes_scratch() -> None:
    campaign = Campaign()
    for target in ("ADR", "AUDIT_BASELINE", "EXTERNAL_ENTITLEMENT", "APPROVED_ORDER", "HISTORICAL_DATA"):
        assert not campaign.authorize_mutation(target)
    assert not campaign.authorize_mutation("future-sensitive-target")
    assert campaign.authorize_mutation("SCRATCH_CODE")
    assert campaign.verify_trace()


def test_contract_must_be_sealed_before_fixture_metrics_are_accepted() -> None:
    c = candidate()
    campaign = Campaign()
    with pytest.raises(ValueError, match="sealed evaluation contract"):
        campaign.run_fixture(c, {"contract_sha256": "bad", "metrics": {"sharpe": 99}})


def test_candidate_needs_lineage_and_research_rationale() -> None:
    c = candidate()
    invalid = Candidate(**{**c.__dict__, "hypothesis_id": c.parent_hypothesis_id})
    with pytest.raises(ValueError, match="new descendant"):
        critique(invalid)


def test_missing_critique_controls_are_reported() -> None:
    c = candidate()
    incomplete = Candidate(**{**c.__dict__, "proposal": "Buy when RSI is low.",
                              "data_availability": "daily data", "mechanism": "RSI rule",
                              "distinction_from_failures": "new RSI version"})
    assert {finding["check"] for finding in critique(incomplete)} == {
        "lookahead", "costs", "multiplicity", "survivorship", "capacity", "novelty"
    }


def test_tampered_event_breaks_hash_chain() -> None:
    campaign = Campaign()
    campaign.authorize("REQUEST_HUMAN_REVIEW")
    campaign.events[0]["payload"]["action"] = "PLACE_ORDER"
    assert not campaign.verify_trace()


def test_candidate_requires_registered_parent_and_preserves_search_family() -> None:
    fixture = {"contract_sha256": seal_contract(candidate().evaluation_contract),
               "metrics": {"net_return": -0.01}, "outcome": "NO_EDGE_FOUND"}
    campaign = Campaign()
    with pytest.raises(ValueError, match="registered baseline or prior descendant"):
        campaign.rehearse(candidate(), fixture)

    campaign.register_baseline_hypothesis("hyp-parent-1", "momentum-family")
    different_family = Candidate(**{**candidate().__dict__, "family_id": "reversal-family"})
    with pytest.raises(ValueError, match="preserve its parent's search-family lineage"):
        campaign.rehearse(different_family, fixture)


def test_lineage_rejects_duplicate_hypothesis_ids_and_restores_from_durable_trace(tmp_path) -> None:
    path = tmp_path / "lineage.sqlite3"
    with pytest.raises(ValueError, match="register baselines"):
        Campaign(trace_store=CampaignTraceStore(path), campaign_id="lineage-seed",
                 hypothesis_families={"root": "momentum"})
    campaign = Campaign(trace_store=CampaignTraceStore(path), campaign_id="lineage-1")
    campaign.register_baseline_hypothesis("hyp-parent-1", "momentum-family")
    first = candidate()
    fixture = {"contract_sha256": seal_contract(first.evaluation_contract),
               "metrics": {"net_return": -0.01}, "outcome": "NO_EDGE_FOUND"}
    campaign.rehearse(first, fixture)
    with pytest.raises(ValueError, match="hypothesis_id must be new"):
        campaign.rehearse(first, fixture)

    resumed = Campaign(trace_store=CampaignTraceStore(path), campaign_id="lineage-1")
    assert resumed.hypothesis_families == {
        "hyp-parent-1": "momentum-family",
        "hyp-child-2": "momentum-family",
    }
    descendant = Candidate(**{
        **first.__dict__,
        "hypothesis_id": "hyp-grandchild-3",
        "parent_hypothesis_id": "hyp-child-2",
    })
    resumed.rehearse(descendant, {
        "contract_sha256": seal_contract(descendant.evaluation_contract),
        "metrics": {"net_return": 0.02}, "outcome": "REVIEW_REQUESTED",
    })
    assert resumed.hypothesis_families["hyp-grandchild-3"] == "momentum-family"
    assert resumed.verify_trace()
