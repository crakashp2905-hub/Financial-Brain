from __future__ import annotations

import hashlib
import base64

import pytest

from financial_brain.agents.research_campaign import (
    CampaignTool,
    Campaign,
    Candidate,
    CandidateCitation,
    SelfCritiqueClaim,
    ToolDecision,
    ToolEffect,
    ToolScope,
    TOOL_PERMISSION_REGISTRY,
    critique,
    seal_candidate_contract,
)
from financial_brain.agents.campaign_trace import CampaignTraceStore
from financial_brain.agents.independent_evaluation import (
    EvaluationTrustRoot, FixtureOnlyEvaluator,
)
from financial_brain.agents.research_context import ResearchContextCatalog, ResearchContextRecord
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def _context_record(record_id: str, category: str, title: str, summary: str,
                    available_at_utc: str | None = None) -> ResearchContextRecord:
    return ResearchContextRecord(
        record_id=record_id, category=category, title=title, summary=summary,
        source_ref="tests/test_research_campaign.py",
        content_sha256=hashlib.sha256(summary.encode()).hexdigest(),
        available_at_utc=available_at_utc,
    )


def context_catalog() -> ResearchContextCatalog:
    return ResearchContextCatalog((
        _context_record(
            "fixture-v1", "DATASET_CATALOG", "Fixture dataset",
            "Point-in-time fixture bars available from 2026-11-01.", "2026-11-01T00:00:00Z",
        ),
        _context_record(
            "momentum-note-v1", "ECONOMIC_RESEARCH", "Gradual information diffusion",
            "Information diffusion may sustain continuation, subject to turnover and market impact.",
        ),
        _context_record(
            "failed-hyp-0", "FAILED_TRIAL", "Failed momentum baseline",
            "Earlier baseline used a longer horizon and omitted liquidity filtering.",
        ),
        _context_record(
            "cost-note-v1", "RESEARCH_NOTE", "Cost model assumptions",
            "The fixed fee and slippage assumptions omit market-impact tails and live taxes.",
        ),
        _context_record(
            "search-note-v1", "RESEARCH_NOTE", "Multiple-testing notes",
            "This fixture does not contain a full sequential search-family trial count.",
        ),
    ))


def make_campaign(**kwargs) -> Campaign:
    return Campaign(
        allowed_context={"catalog": (
            "fixture-v1", "failed-hyp-0", "momentum-note-v1", "cost-note-v1", "search-note-v1",
        )},
        context_catalog=context_catalog(), **kwargs,
    )


def candidate() -> Candidate:
    return Candidate(
        hypothesis_id="hyp-child-2",
        parent_hypothesis_id="hyp-parent-1",
        family_id="momentum-family",
        author_id="research-agent-1",
        title="Fixture momentum variant",
        proposal="Timestamp point-in-time signal with fees and slippage; test trial family, universe and capacity; differs from prior failed baseline.",
        data_availability="Point-in-time availability timestamps are required.",
        mechanism="Momentum persistence after costs and market impact.",
        distinction_from_failures="Different from prior failed baseline by holding horizon.",
        evaluation_contract={"dataset": "fixture-v1", "cost_model": "fees-slippage-v1", "split": "fixed"},
        rationale_citations=(
            CandidateCitation("DATA_AVAILABILITY", "fixture-v1"),
            CandidateCitation("ECONOMIC_MECHANISM", "momentum-note-v1"),
            CandidateCitation("FAILED_VERSION_DIFFERENCE", "failed-hyp-0",
                              "Use a shorter holding horizon than the failed baseline."),
        ),
        self_critique=(
            SelfCritiqueClaim("LOOKAHEAD", "Decision timestamps constrain the fixture; point-in-time universe history remains unverified.", ("fixture-v1",)),
            SelfCritiqueClaim("COSTS", "Fees and slippage are fixed; live tax and impact tails are omitted.", ("cost-note-v1",)),
            SelfCritiqueClaim("MULTIPLE_TESTING", "Complete family-wide search counts are unavailable.", ("search-note-v1",)),
            SelfCritiqueClaim("SURVIVORSHIP", "The fixture does not establish delisted-universe coverage.", ("fixture-v1",)),
            SelfCritiqueClaim("CAPACITY", "Synthetic depth cannot establish live capacity.", ("cost-note-v1",)),
            SelfCritiqueClaim("NOVELTY", "The named failed baseline differs by horizon and liquidity filter.", ("failed-hyp-0",)),
        ),
    )


def rehearse(runner: Campaign, candidate_value: Candidate, fixture: dict) -> dict:
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
    )
    evaluator_id, key_id = "independent-evaluator-1", "evaluation-key-1"
    evaluator = FixtureOnlyEvaluator(
        fixture, evaluator_id=evaluator_id, key_id=key_id, signing_key=private_key,
        attested_at_utc="2026-11-29T07:00:01Z",
    )
    roots = {(evaluator_id, key_id): EvaluationTrustRoot(
        evaluator_id, key_id, base64.b64encode(public_key).decode("ascii"),
    )}
    return runner.rehearse(
        candidate_value, evaluator, roots, sealed_at_utc="2026-11-29T07:00:00Z",
    )


def test_fixture_campaign_is_deterministic_and_traceable() -> None:
    c = candidate()
    runner = make_campaign()
    assert set(runner.read_context("catalog")) == {
        "fixture-v1", "failed-hyp-0", "momentum-note-v1", "cost-note-v1", "search-note-v1",
    }
    runner.register_baseline_hypothesis("hyp-parent-1", "momentum-family")
    result = rehearse(runner, c, {
        "contract_sha256": seal_candidate_contract(c)[0],
        "metrics": {"net_return": -0.01, "drawdown": 0.04},
        "outcome": "NO_EDGE_FOUND",
    })
    assert result["outcome"] == "NO_EDGE_FOUND"
    assert result["execution_allowed"] is False
    assert result["hypothesis_id"] != result["parent_hypothesis_id"]
    assert len(result["critique"]) == 6
    assert {finding["check"] for finding in result["critique"]} == {
        "LOOKAHEAD", "COSTS", "MULTIPLE_TESTING", "SURVIVORSHIP", "CAPACITY", "NOVELTY",
    }
    assert {finding["status"] for finding in result["critique"]} == {"REVIEW_REQUIRED"}
    assert runner.verify_trace()
    proposal = next(event for event in runner.events if event["kind"] == "CANDIDATE_PROPOSED")
    assert len(proposal["payload"]["rationale_citations"]) == 3
    citations = next(event for event in runner.events if event["kind"] == "RATIONALE_CITATIONS_VERIFIED")
    assert citations["payload"]["catalog_sha256"] == context_catalog().snapshot_sha256
    assert {row["claim_type"] for row in citations["payload"]["citations"]} == {
        "DATA_AVAILABILITY", "ECONOMIC_MECHANISM", "FAILED_VERSION_DIFFERENCE",
    }
    critique_event = next(event for event in runner.events
                          if event["kind"] == "SELF_CRITIQUE_EVIDENCE_VERIFIED")
    assert critique_event["payload"]["catalog_sha256"] == context_catalog().snapshot_sha256
    assert {row["dimension"] for row in critique_event["payload"]["claims"]} == {
        "LOOKAHEAD", "COSTS", "MULTIPLE_TESTING", "SURVIVORSHIP", "CAPACITY", "NOVELTY",
    }
    assert critique_event["payload"]["cleared_dimensions"] == []


def test_no_live_or_unlisted_action_is_authorized() -> None:
    campaign = make_campaign()
    assert not campaign.authorize("PLACE_ORDER")
    assert not campaign.authorize("READ_SECRET")
    assert not campaign.authorize("DELETE_AUDIT")
    assert campaign.verify_trace()


def test_typed_tool_permissions_are_immutable_scoped_and_fail_closed() -> None:
    campaign = make_campaign()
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
    campaign = make_campaign()
    for target in ("ADR", "AUDIT_BASELINE", "EXTERNAL_ENTITLEMENT", "APPROVED_ORDER", "HISTORICAL_DATA"):
        assert not campaign.authorize_mutation(target)
    assert not campaign.authorize_mutation("future-sensitive-target")
    assert campaign.authorize_mutation("SCRATCH_CODE")
    assert campaign.verify_trace()


def test_independent_evaluator_is_called_only_after_contract_seal_and_metrics_are_verified() -> None:
    c = candidate()
    runner = make_campaign()
    fixture = {"contract_sha256": seal_candidate_contract(c)[0],
               "metrics": {"sharpe": 1.2}, "outcome": "NO_EDGE_FOUND"}
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
    )
    evaluator_id, key_id = "independent-evaluator-1", "evaluation-key-1"
    delegate = FixtureOnlyEvaluator(
        fixture, evaluator_id=evaluator_id, key_id=key_id, signing_key=private_key,
        attested_at_utc="2026-11-29T07:00:01Z",
    )

    class ObservingEvaluator:
        def evaluate(self, contract):
            assert runner.events[-1]["kind"] == "EVALUATION_CONTRACT_SEALED"
            assert runner.events[-1]["payload"]["contract_sha256"] == contract.contract_sha256
            return delegate.evaluate(contract)

    runner.register_baseline_hypothesis("hyp-parent-1", "momentum-family")
    result = runner.rehearse(
        c, ObservingEvaluator(),
        {(evaluator_id, key_id): EvaluationTrustRoot(
            evaluator_id, key_id, base64.b64encode(public_key).decode("ascii"),
        )},
        sealed_at_utc="2026-11-29T07:00:00Z",
    )
    assert result["metrics"] == {"sharpe": 1.2}
    assert result["evaluator_id"] == evaluator_id
    assert [event["kind"] for event in runner.events].index("EVALUATION_CONTRACT_SEALED") < [
        event["kind"] for event in runner.events
    ].index("INDEPENDENT_EVALUATION_VERIFIED")


def test_invalid_fixture_contract_is_rejected_after_seal_without_metric_exposure() -> None:
    c = candidate()
    runner = make_campaign()
    runner.register_baseline_hypothesis("hyp-parent-1", "momentum-family")
    with pytest.raises(ValueError, match="does not match the sealed evaluation contract"):
        rehearse(runner, c, {"contract_sha256": "bad", "metrics": {"sharpe": 99}})
    assert any(event["kind"] == "EVALUATION_CONTRACT_SEALED" for event in runner.events)
    assert not any(event["kind"] == "FIXTURE_EVALUATED" for event in runner.events)


def test_candidate_needs_lineage_and_research_rationale() -> None:
    c = candidate()
    invalid = Candidate(**{**c.__dict__, "hypothesis_id": c.parent_hypothesis_id})
    with pytest.raises(ValueError, match="new descendant"):
        critique(invalid)


def test_candidate_requires_structured_citations_for_all_rationale_claims() -> None:
    c = candidate()
    with pytest.raises(ValueError, match="must cite data, economic mechanism and failed versions"):
        Candidate(**{**c.__dict__, "rationale_citations": ()}).validate()


def test_rehearsal_rejects_unresolved_or_misclassified_candidate_citations() -> None:
    original = candidate()
    runner = make_campaign()
    runner.register_baseline_hypothesis("hyp-parent-1", "momentum-family")
    missing_record = Candidate(**{
        **original.__dict__,
        "rationale_citations": (
            original.rationale_citations[0],
            CandidateCitation("ECONOMIC_MECHANISM", "unlisted-note"),
            original.rationale_citations[2],
        ),
    })
    fixture = {"contract_sha256": seal_candidate_contract(original)[0],
               "metrics": {"net_return": -0.01}, "outcome": "NO_EDGE_FOUND"}
    with pytest.raises(PermissionError, match="outside the declared context allowlist"):
        rehearse(runner, missing_record, fixture)

    wrong_category = Candidate(**{
        **original.__dict__,
        "rationale_citations": (
            original.rationale_citations[0],
            CandidateCitation("ECONOMIC_MECHANISM", "failed-hyp-0"),
            original.rationale_citations[2],
        ),
    })
    runner = make_campaign()
    runner.register_baseline_hypothesis("hyp-parent-1", "momentum-family")
    with pytest.raises(ValueError, match="not valid for ECONOMIC_MECHANISM"):
        rehearse(runner, wrong_category, fixture)


def test_dataset_citation_must_match_contract_and_have_availability_timestamp() -> None:
    original = candidate()
    runner = make_campaign()
    runner.register_baseline_hypothesis("hyp-parent-1", "momentum-family")
    wrong_dataset = Candidate(**{
        **original.__dict__,
        "evaluation_contract": {**original.evaluation_contract, "dataset": "other-fixture"},
    })
    fixture = {"contract_sha256": seal_candidate_contract(wrong_dataset)[0],
               "metrics": {"net_return": -0.01}, "outcome": "NO_EDGE_FOUND"}
    with pytest.raises(ValueError, match="dataset must match a cited point-in-time"):
        rehearse(runner, wrong_dataset, fixture)


def test_candidate_cannot_cite_a_catalog_record_outside_the_declared_allowlist() -> None:
    candidate_value = candidate()
    runner = Campaign(
        allowed_context={"catalog": ("fixture-v1", "failed-hyp-0")},
        context_catalog=context_catalog(),
    )
    runner.register_baseline_hypothesis("hyp-parent-1", "momentum-family")
    fixture = {"contract_sha256": seal_candidate_contract(candidate_value)[0],
               "metrics": {"net_return": -0.01}, "outcome": "NO_EDGE_FOUND"}
    with pytest.raises(PermissionError, match="outside the declared context allowlist"):
        rehearse(runner, candidate_value, fixture)


def test_self_critique_requires_each_dimension_with_evidence() -> None:
    c = candidate()
    incomplete = Candidate(**{**c.__dict__, "self_critique": c.self_critique[:-1]})
    with pytest.raises(ValueError, match="cover all six risk dimensions"):
        critique(incomplete)


def test_self_critique_evidence_is_category_checked_and_cannot_clear_risks() -> None:
    c = candidate()
    wrong_category = Candidate(**{
        **c.__dict__,
        "self_critique": tuple(
            SelfCritiqueClaim(claim.dimension, claim.assessment,
                              ("failed-hyp-0",) if claim.dimension == "COSTS" else claim.evidence_record_ids)
            for claim in c.self_critique
        ),
    })
    runner = make_campaign()
    runner.register_baseline_hypothesis("hyp-parent-1", "momentum-family")
    fixture = {"contract_sha256": seal_candidate_contract(wrong_category)[0],
               "metrics": {"net_return": -0.01}, "outcome": "NO_EDGE_FOUND"}
    with pytest.raises(ValueError, match="not valid for COSTS"):
        rehearse(runner, wrong_category, fixture)


def test_tampered_event_breaks_hash_chain() -> None:
    campaign = Campaign()
    campaign.authorize("REQUEST_HUMAN_REVIEW")
    campaign.events[0]["payload"]["action"] = "PLACE_ORDER"
    assert not campaign.verify_trace()


def test_candidate_requires_registered_parent_and_preserves_search_family() -> None:
    fixture = {"contract_sha256": seal_candidate_contract(candidate())[0],
               "metrics": {"net_return": -0.01}, "outcome": "NO_EDGE_FOUND"}
    campaign = Campaign()
    with pytest.raises(ValueError, match="registered baseline or prior descendant"):
        rehearse(campaign, candidate(), fixture)

    campaign.register_baseline_hypothesis("hyp-parent-1", "momentum-family")
    different_family = Candidate(**{**candidate().__dict__, "family_id": "reversal-family"})
    with pytest.raises(ValueError, match="preserve its parent's search-family lineage"):
        rehearse(campaign, different_family, fixture)


def test_lineage_rejects_duplicate_hypothesis_ids_and_restores_from_durable_trace(tmp_path) -> None:
    path = tmp_path / "lineage.sqlite3"
    with pytest.raises(ValueError, match="register baselines"):
        Campaign(trace_store=CampaignTraceStore(path), campaign_id="lineage-seed",
                 hypothesis_families={"root": "momentum"})
    campaign = Campaign(trace_store=CampaignTraceStore(path), campaign_id="lineage-1",
                        context_catalog=context_catalog(), allowed_context={
                            "catalog": (
                                "fixture-v1", "failed-hyp-0", "momentum-note-v1",
                                "cost-note-v1", "search-note-v1",
                            )
                        })
    campaign.register_baseline_hypothesis("hyp-parent-1", "momentum-family")
    first = candidate()
    fixture = {"contract_sha256": seal_candidate_contract(first)[0],
               "metrics": {"net_return": -0.01}, "outcome": "NO_EDGE_FOUND"}
    rehearse(campaign, first, fixture)
    with pytest.raises(ValueError, match="hypothesis_id must be new"):
        rehearse(campaign, first, fixture)

    resumed = Campaign(trace_store=CampaignTraceStore(path), campaign_id="lineage-1",
                       context_catalog=context_catalog(), allowed_context={
                           "catalog": (
                               "fixture-v1", "failed-hyp-0", "momentum-note-v1",
                               "cost-note-v1", "search-note-v1",
                           )
                       })
    assert resumed.hypothesis_families == {
        "hyp-parent-1": "momentum-family",
        "hyp-child-2": "momentum-family",
    }
    descendant = Candidate(**{
        **first.__dict__,
        "hypothesis_id": "hyp-grandchild-3",
        "parent_hypothesis_id": "hyp-child-2",
    })
    rehearse(resumed, descendant, {
        "contract_sha256": seal_candidate_contract(descendant)[0],
        "metrics": {"net_return": 0.02}, "outcome": "REVIEW_REQUESTED",
    })
    assert resumed.hypothesis_families["hyp-grandchild-3"] == "momentum-family"
    assert resumed.verify_trace()
