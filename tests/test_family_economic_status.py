from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

from financial_brain.forward_edge.family_economic_status import (
    FamilyAssessment,
    FamilyGateEvidence,
    FamilyStatusError,
    FrozenFamilyClassificationPolicy,
    GateState,
    classify_family_status,
)


FREEZE = datetime(2025, 12, 1, tzinfo=timezone.utc)
AS_OF = datetime(2026, 12, 1, tzinfo=timezone.utc)


def policy():
    return FrozenFamilyClassificationPolicy("family-policy-v1", FREEZE, date(2026, 1, 1), 60)


def gates(default=GateState.UNKNOWN):
    names = (
        "paper_observation", "predictive_skill", "positive_after_cost_candidate", "risk_acceptance",
        "independent_forward_custody", "positive_net_alpha_lcb", "cost_stress_robust",
        "cash_controls", "regulatory_compliance", "broker_permissions", "broker_rehearsal",
        "human_broker_approval",
    )
    return tuple(FamilyGateEvidence(name, default, AS_OF, f"{index:064x}")
                 for index, name in enumerate(names, start=1))


def assessment(*, tier="LOCAL_PAPER", sessions=20, gate_state=GateState.UNKNOWN,
               cash_review=False, overrides=None):
    rows = list(gates(gate_state))
    values = {row.gate_id: row for row in rows}
    for name, state in (overrides or {}).items():
        values[name] = replace(values[name], state=state)
    return FamilyAssessment("nifty-swing-family", tier, AS_OF, sessions,
                            tuple(values[name] for name in sorted(values)), cash_review)


def test_shadow_unproven_promising_and_rejected_are_distinct():
    assert classify_family_status(policy=policy(), assessment=assessment(
        tier="SHADOW", overrides={"paper_observation": GateState.FAIL})) ["status"] == "SHADOW"

    unproven = classify_family_status(policy=policy(), assessment=assessment(
        overrides={"paper_observation": GateState.UNKNOWN}))
    assert unproven["status"] == "PAPER_UNPROVEN"

    promising = classify_family_status(policy=policy(), assessment=assessment(overrides={
        "paper_observation": GateState.PASS,
        "predictive_skill": GateState.PASS,
        "positive_after_cost_candidate": GateState.PASS,
        "risk_acceptance": GateState.PASS,
    }))
    assert promising["status"] == "PAPER_PROMISING"

    rejected = classify_family_status(policy=policy(), assessment=assessment(overrides={
        "paper_observation": GateState.PASS,
        "predictive_skill": GateState.PASS,
        "positive_after_cost_candidate": GateState.FAIL,
        "risk_acceptance": GateState.PASS,
    }))
    assert rejected["status"] == "REJECTED"


def test_confirmed_requires_independent_forward_evidence_and_60_sessions():
    pass_gates = {name: GateState.PASS for name in (
        "paper_observation", "predictive_skill", "positive_after_cost_candidate", "risk_acceptance",
        "independent_forward_custody", "positive_net_alpha_lcb", "cost_stress_robust",
    )}
    local = classify_family_status(policy=policy(), assessment=assessment(
        tier="LOCAL_PAPER", sessions=100, overrides=pass_gates))
    assert local["status"] == "PAPER_PROMISING"

    too_short = classify_family_status(policy=policy(), assessment=assessment(
        tier="INDEPENDENT_FORWARD", sessions=59, overrides=pass_gates))
    assert too_short["status"] == "PAPER_PROMISING"

    confirmed = classify_family_status(policy=policy(), assessment=assessment(
        tier="INDEPENDENT_FORWARD", sessions=60, overrides=pass_gates))
    assert confirmed["status"] == "PAPER_CONFIRMED"
    assert confirmed["live_trading_authorized"] is False
    assert confirmed["broker_orders_authorized"] is False


def test_cash_review_and_broker_eligibility_never_authorize_execution():
    confirmation = {name: GateState.PASS for name in (
        "paper_observation", "predictive_skill", "positive_after_cost_candidate", "risk_acceptance",
        "independent_forward_custody", "positive_net_alpha_lcb", "cost_stress_robust",
    )}
    review = classify_family_status(policy=policy(), assessment=assessment(
        tier="INDEPENDENT_FORWARD", sessions=80, cash_review=True, overrides=confirmation))
    assert review["status"] == "CASH_REVIEW_ONLY"

    all_ops = confirmation | {name: GateState.PASS for name in (
        "cash_controls", "regulatory_compliance", "broker_permissions", "broker_rehearsal")}
    eligible = classify_family_status(policy=policy(), assessment=assessment(
        tier="INDEPENDENT_FORWARD", sessions=80, cash_review=True, overrides=all_ops))
    assert eligible["status"] == "BROKER_APPROVAL_ELIGIBLE"
    assert eligible["live_trading_authorized"] is False
    assert eligible["broker_orders_authorized"] is False

    denied = classify_family_status(policy=policy(), assessment=assessment(
        tier="INDEPENDENT_FORWARD", sessions=80, cash_review=True,
        overrides=all_ops | {"human_broker_approval": GateState.FAIL}))
    assert denied["status"] == "CASH_REVIEW_ONLY"


def test_frozen_gates_and_sources_are_complete_unique_and_pre_asof():
    data = assessment(overrides={"paper_observation": GateState.PASS})
    with pytest.raises(FamilyStatusError, match="exactly one"):
        classify_family_status(policy=policy(), assessment=replace(data, gates=data.gates[:-1]))
    future_gate = replace(data.gates[0], evaluated_at_utc=AS_OF.replace(year=2027))
    with pytest.raises(FamilyStatusError, match="after the assessment"):
        classify_family_status(policy=policy(), assessment=replace(data, gates=(future_gate, *data.gates[1:])))
    with pytest.raises(FamilyStatusError, match="minimum of at least 60"):
        FrozenFamilyClassificationPolicy("bad", FREEZE, date(2026, 1, 1), 10)
