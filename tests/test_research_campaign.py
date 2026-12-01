from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.agents.research_campaign import (
    Campaign,
    Candidate,
    critique,
    seal_contract,
)
from financial_brain.learning.lifecycle import LearningLifecycle, TrialIdentity

GATE = {
    "effective_sample_size": 50,
    "minimum_sample_size": 30,
    "leakage_detected": False,
    "data_fresh": True,
    "rights_allowed": True,
    "expected_gross_edge_bps": 22,
    "expected_cost_bps": 5,
    "action_safe": True,
    "evidence_sha256": "a" * 64,
}
OUTCOME_EVIDENCE = {
    "evidence_id": "campaign-fixture-evidence",
    "sha256": "a" * 64,
    "available_at_utc": "2026-11-30T09:00:00Z",
    "source_id": "fixture-catalog-v1",
}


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
        evaluation_contract={
            "dataset": "fixture-v1", "cost_model": "fees-slippage-v1", "split": "fixed",
            "feature_available_at": "2026-11-30T00:00:00Z", "decision_at": "2026-12-01T00:00:00Z",
            "cost_bps": 8, "family_trials": 1, "multiplicity_adjustment": "none-needed-single-test",
            "universe_mode": "POINT_IN_TIME", "delisted_included": True,
            "participation_rate": 0.02, "impact_model": "frozen-impact-v1",
            "baseline_id": "frozen-baseline-v1", "failed_variants_checked": True,
        },
    )


def test_fixture_campaign_is_deterministic_and_traceable() -> None:
    c = candidate()
    campaign = Campaign(allowed_context={"catalog": ("fixture-v1", "failed-hyp-0")})
    assert campaign.read_context("catalog") == ("fixture-v1", "failed-hyp-0")
    result = campaign.rehearse(c, {
        "contract_sha256": seal_contract(c.evaluation_contract),
        "metrics": {"net_return": -0.01, "drawdown": 0.04},
        "outcome": "NO_EDGE_FOUND",
        "research_gate": GATE,
        "outcome_evidence": OUTCOME_EVIDENCE,
        "evaluated_at_utc": "2026-11-30T10:00:00Z",
    })
    assert result["outcome"] == "NO_EDGE_FOUND"
    assert result["execution_allowed"] is False
    assert result["hypothesis_id"] != result["parent_hypothesis_id"]
    assert result["critique"] == []
    assert result["forward_edge_claim"]["tier"] == "FIXTURE"
    assert result["forward_edge_claim"]["outcome_sha256"] == result["research_outcome"]["record_sha256"]
    assert result["forward_edge_claim"]["promotion_allowed"] is False
    assert result["forward_edge_claim"]["release_authorized"] is False
    assert campaign.verify_trace()


def test_fixture_outcome_advances_matching_durable_trial_with_outcome_digest(tmp_path) -> None:
    c = candidate()
    ledger = LearningLifecycle(tmp_path / "learning.sqlite")
    started = datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc)
    identity = TrialIdentity(
        trial_id=c.hypothesis_id, hypothesis_sha256="a" * 64,
        family=c.family_id, universe=("NSE:INFY",), horizon="intraday_5m",
        dataset_version="fixture-v1", dataset_sha256="b" * 64,
        feature_set=("returns_1m",), feature_schema_sha256="c" * 64,
        contract_bundle_sha256="d" * 64, action_space=("BUY", "NO_TRADE"),
        reward_definition_sha256="e" * 64, risk_coefficients_sha256="f" * 64,
        code_sha256="1" * 64, cost_model_sha256="2" * 64,
    )
    ledger.create_trial(identity, event_id="campaign:hypothesis", actor_id="research-agent",
                        actor_type="RESEARCH_AGENT", reason="register fixture campaign trial",
                        evidence_sha256="3" * 64, occurred_at=started)
    ledger.advance(c.hypothesis_id, state="REGISTERED", event_id="campaign:registered",
                   actor_id="reviewer", actor_type="HUMAN_REVIEWER", reason="approved registration",
                   evidence_sha256="4" * 64, occurred_at=started + timedelta(minutes=1))
    ledger.advance(c.hypothesis_id, state="TRAINED", event_id="campaign:trained",
                   actor_id="executor", actor_type="EXPERIMENT_EXECUTOR", reason="fixture experiment run",
                   evidence_sha256="5" * 64, occurred_at=started + timedelta(minutes=2))

    result = Campaign().run_fixture(c, {
        "contract_sha256": seal_contract(c.evaluation_contract),
        "metrics": {"net_return": -0.01}, "outcome": "NO_EDGE_FOUND",
        "research_gate": GATE, "outcome_evidence": OUTCOME_EVIDENCE,
        "evaluated_at_utc": "2026-11-30T10:00:00Z",
    }, learning_lifecycle=ledger, evaluator_id="fixture-evaluator")

    linked = result["learning_lifecycle_event"]
    assert linked["state"] == "OOS_TESTED"
    assert linked["outcome_sha256"] == result["research_outcome"]["record_sha256"]
    event = ledger.events(c.hypothesis_id)[-1]
    assert event["event_sha256"] == linked["event_sha256"]
    assert event["evidence_sha256"] == linked["outcome_sha256"]
    assert event["actor_type"] == "EVALUATOR"
    assert ledger.verify()
    ledger.close()


def test_no_live_or_unlisted_action_is_authorized() -> None:
    campaign = Campaign()
    assert not campaign.authorize("PLACE_ORDER")
    assert not campaign.authorize("READ_SECRET")
    assert not campaign.authorize("DELETE_AUDIT")
    assert campaign.verify_trace()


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


def test_shared_research_gate_rejects_candidate_before_it_counts_as_evaluated_failure():
    c = candidate()
    campaign = Campaign()
    result = campaign.run_fixture(c, {
        "contract_sha256": seal_contract(c.evaluation_contract),
        "metrics": {"net_return": 0.50},
        "outcome": "NO_EDGE_FOUND",
        "research_gate": GATE | {
            "effective_sample_size": 2,
            "leakage_detected": True,
            "data_fresh": False,
            "rights_allowed": None,
            "expected_gross_edge_bps": 2,
            "expected_cost_bps": 5,
            "action_safe": False,
        },
        "outcome_evidence": OUTCOME_EVIDENCE,
        "evaluated_at_utc": "2026-11-30T10:00:00Z",
    })

    assert result["outcome"] == "REJECTED"
    assert result["proposed_outcome"] == "NO_EDGE_FOUND"
    assert result["rejection_codes"] == [
        "INSUFFICIENT_SAMPLE", "LEAKAGE_DETECTED", "STALE_DATA", "MISSING_RIGHTS",
        "EXCESSIVE_COST", "UNSAFE_ACTION",
    ]
    assert result["research_gate_eligible"] is False
    assert result["research_outcome"]["status"] == "INSUFFICIENT_EVIDENCE"
    assert result["research_outcome"]["evidence_tier"] == "FIXTURE"
    assert result["research_outcome"]["promotion_authority"] is False
    assert campaign.finalize_search([result])["status"] == "SEARCH_INCOMPLETE"
    assert campaign.verify_trace()


def test_campaign_requires_typed_shared_gate_inputs():
    c = candidate()
    with pytest.raises(ValueError, match="research_gate"):
        Campaign().run_fixture(c, {
            "contract_sha256": seal_contract(c.evaluation_contract),
            "metrics": {"net_return": 0.01},
            "outcome": "NO_EDGE_FOUND",
        })


def test_typed_outcome_must_bind_gate_evidence():
    c = candidate()
    with pytest.raises(ValueError, match="bind the shared research-gate evidence digest"):
        Campaign().run_fixture(c, {
            "contract_sha256": seal_contract(c.evaluation_contract),
            "metrics": {"net_return": 0.01},
            "outcome": "NO_EDGE_FOUND",
            "research_gate": GATE,
            "outcome_evidence": OUTCOME_EVIDENCE | {"sha256": "b" * 64},
            "evaluated_at_utc": "2026-11-30T10:00:00Z",
        })


def test_candidate_needs_lineage_and_research_rationale() -> None:
    c = candidate()
    invalid = Candidate(**{**c.__dict__, "hypothesis_id": c.parent_hypothesis_id})
    with pytest.raises(ValueError, match="new descendant"):
        critique(invalid)


def test_missing_critique_controls_are_reported() -> None:
    c = candidate()
    incomplete = Candidate(**{**c.__dict__, "proposal": "Buy when RSI is low.",
                              "data_availability": "daily data", "mechanism": "RSI rule",
                              "distinction_from_failures": "new RSI version",
                              "evaluation_contract": {"dataset": "fixture-v1"}})
    assert {finding["check"] for finding in critique(incomplete)} == {
        "lookahead", "costs", "multiplicity", "survivorship", "capacity", "novelty"
    }


def test_tampered_event_breaks_hash_chain() -> None:
    campaign = Campaign()
    campaign.authorize("REQUEST_HUMAN_REVIEW")
    campaign.events[0]["payload"]["action"] = "PLACE_ORDER"
    assert not campaign.verify_trace()


def test_search_reports_no_new_edge_only_when_all_candidates_were_evaluated_and_failed() -> None:
    campaign = Campaign()
    report = campaign.finalize_search([
        {"hypothesis_id": "h1", "outcome": "NO_EDGE_FOUND"},
        {"hypothesis_id": "h2", "outcome": "NO_EDGE_FOUND"},
    ])
    assert report["status"] == "NO_NEW_EDGE_FOUND"
    assert report["winner_selected"] is False
    assert report["promotion_granted"] is False
    assert campaign.verify_trace()


@pytest.mark.parametrize("outcome", ["REJECTED", "REVIEW_REQUESTED"])
def test_untried_or_review_pending_candidate_keeps_search_incomplete(outcome: str) -> None:
    report = Campaign().finalize_search([
        {"hypothesis_id": "h1", "outcome": "NO_EDGE_FOUND"},
        {"hypothesis_id": "h2", "outcome": outcome},
    ])
    assert report["status"] == "SEARCH_INCOMPLETE"
    assert report["winner_selected"] is False


def test_search_refuses_empty_duplicate_or_malformed_result_sets() -> None:
    campaign = Campaign()
    with pytest.raises(ValueError, match="at least one"):
        campaign.finalize_search([])
    with pytest.raises(ValueError, match="unique"):
        campaign.finalize_search([
            {"hypothesis_id": "h1", "outcome": "NO_EDGE_FOUND"},
            {"hypothesis_id": "h1", "outcome": "NO_EDGE_FOUND"},
        ])
    with pytest.raises(ValueError, match="supported terminal"):
        campaign.finalize_search([{"hypothesis_id": "h1", "outcome": "PROFITABLE"}])
