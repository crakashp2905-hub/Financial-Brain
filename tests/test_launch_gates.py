from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from scripts.validate_launch_gates import CONTRACT, validate
from financial_brain.forward_edge.release import (
    EconomicOutcome, PRODUCTION_LAUNCH_GATES, classify_economic_outcome,
    evaluate_production_launch,
)


def test_five_desk_launch_gate_contract_is_complete_and_fail_closed() -> None:
    validate()
    body = json.loads(CONTRACT.read_text(encoding="utf-8"))
    assert body["promotion_policy"]["physical_orders_enabled"] is False
    assert body["promotion_policy"]["live_cash_enabled"] is False
    assert {row["desk"] for row in body["desks"]} == {
        "SWING", "INTRADAY", "OPTIONS", "ETF", "MUTUAL_FUND"
    }
    broker = next(row for row in body["evidence_labels"] if row["label"] == "BROKER_APPROVED")
    assert broker["kind"] == "DEPLOYMENT_GATE"
    assert broker["current_state"] == "BLOCKED"
    assert broker["canonical_class"] is None


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda body: body["promotion_policy"].update(physical_orders_enabled=True), "physical orders"),
        (lambda body: body["promotion_policy"].update(failed_or_unknown_gate_action="ALLOW"), "fail-closed"),
        (lambda body: next(row for row in body["evidence_labels"] if row["label"] == "LOCAL_PAPER")["requirements"].remove("permitted source and use"), "source/use permission"),
        (lambda body: next(row for row in body["evidence_labels"] if row["label"] == "BROKER_APPROVED").update(current_state="APPROVED"), "separate blocked deployment gate"),
        (lambda body: next(row for row in body["desks"] if row["desk"] == "OPTIONS").update(desk_preflight=[]), "desk-specific gates"),
    ],
)
def test_contract_rejects_unsafe_or_incomplete_gate_changes(
    mutation: Callable[[dict[str, Any]], None], message: str,
) -> None:
    body = json.loads(CONTRACT.read_text(encoding="utf-8"))
    mutation(body)
    with pytest.raises(ValueError, match=message):
        validate(body)


@pytest.mark.parametrize("gate", PRODUCTION_LAUNCH_GATES)
def test_any_red_production_gate_blocks_launch(gate: str) -> None:
    states = {name: "GREEN" for name in PRODUCTION_LAUNCH_GATES}
    states[gate] = "RED"
    result = evaluate_production_launch(states)
    assert result.status == "RED"
    assert gate in result.blocked_gates
    assert result.launch_permitted is False
    assert len(result.report_sha256) == 64


def test_unknown_or_unexpected_gate_fails_closed_and_all_green_still_cannot_enable_orders() -> None:
    missing = {name: "GREEN" for name in PRODUCTION_LAUNCH_GATES if name != "liquidity"}
    result = evaluate_production_launch(missing)
    assert result.status == "RED"
    assert "liquidity" in result.blocked_gates
    assert not result.launch_permitted

    extra = evaluate_production_launch({
        **{name: "GREEN" for name in PRODUCTION_LAUNCH_GATES}, "typo_gate": "GREEN",
    })
    assert extra.status == "RED"
    assert "UNEXPECTED:typo_gate" in extra.blocked_gates
    assert not extra.launch_permitted

    all_green = evaluate_production_launch({name: "GREEN" for name in PRODUCTION_LAUNCH_GATES})
    assert all_green.status == "RED"
    assert "physical_order_policy" in all_green.blocked_gates
    assert "PHYSICAL_ORDER_ROUTING_DISABLED_BY_BUILD_POLICY" in all_green.reasons
    assert all_green.launch_permitted is False


def test_economic_outcome_distinguishes_complete_negative_results_from_missing_evidence() -> None:
    assert classify_economic_outcome(
        candidate_count=0, evaluated_count=0, qualifying_count=0, evidence_complete=False
    ) is EconomicOutcome.INSUFFICIENT_EVIDENCE
    assert classify_economic_outcome(
        candidate_count=3, evaluated_count=2, qualifying_count=0, evidence_complete=True
    ) is EconomicOutcome.INSUFFICIENT_EVIDENCE
    assert classify_economic_outcome(
        candidate_count=3, evaluated_count=3, qualifying_count=0, evidence_complete=True
    ) is EconomicOutcome.NO_PROFITABLE_STRATEGY_FOUND
    assert classify_economic_outcome(
        candidate_count=3, evaluated_count=3, qualifying_count=0, evidence_complete=True,
        training_reward_positive=True,
    ) is EconomicOutcome.NO_CONFIRMED_EDGE
    assert classify_economic_outcome(
        candidate_count=3, evaluated_count=3, qualifying_count=1, evidence_complete=True
    ) is EconomicOutcome.QUALIFYING_CANDIDATE_FOUND
    assert classify_economic_outcome(
        candidate_count=3, evaluated_count=2, qualifying_count=0, evidence_complete=False,
        training_reward_positive=True,
    ) is EconomicOutcome.INSUFFICIENT_EVIDENCE


def test_economic_outcome_rejects_inconsistent_counts_and_non_boolean_completeness() -> None:
    with pytest.raises(ValueError, match="internally inconsistent"):
        classify_economic_outcome(
            candidate_count=1, evaluated_count=2, qualifying_count=0, evidence_complete=True)
    with pytest.raises(ValueError, match="non-negative integers"):
        classify_economic_outcome(
            candidate_count=True, evaluated_count=0, qualifying_count=0, evidence_complete=True)
    with pytest.raises(ValueError, match="must be boolean"):
        classify_economic_outcome(
            candidate_count=0, evaluated_count=0, qualifying_count=0, evidence_complete=1)
    with pytest.raises(ValueError, match="training reward state must be boolean"):
        classify_economic_outcome(
            candidate_count=1, evaluated_count=1, qualifying_count=0, evidence_complete=True,
            training_reward_positive=1)
