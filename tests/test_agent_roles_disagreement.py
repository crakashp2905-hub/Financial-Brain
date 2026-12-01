from __future__ import annotations

from datetime import datetime, timezone

import pytest

from financial_brain.agents.disagreement import (
    DisagreementError,
    SpecialistOpinion,
    resolve_disagreement,
)
from financial_brain.agents.roles import (
    AgentRole,
    AgentRoleError,
    DEFAULT_RESEARCH_ROLES,
    RoleAssignment,
    RoleRegistry,
)


AT = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
INPUT_HASH = "a" * 64
DATA_HASH = "b" * 64


def opinion(agent: str, stance: str, *, data: tuple[str, ...] = (),
            veto: bool = False, at: datetime = AT) -> SpecialistOpinion:
    return SpecialistOpinion(agent, stance, INPUT_HASH, at, ("evidence:shared",), data, veto)  # type: ignore[arg-type]


def test_default_roles_assign_six_distinct_actors_and_no_physical_authority():
    body = DEFAULT_RESEARCH_ROLES.body()
    assert len(body["assignments"]) == 6
    assert len({row["agent_id"] for row in body["assignments"]}) == 6
    assert {row["role"] for row in body["assignments"]} == {role.value for role in AgentRole}
    assert all(row["may_authorize_physical_orders"] is False for row in body["assignments"])
    assert DEFAULT_RESEARCH_ROLES.agent_for(AgentRole.RISK_CRITIC) == "critic-portfolio-risk"


def test_role_registry_rejects_overlapping_or_incomplete_assignments():
    assignments = list(DEFAULT_RESEARCH_ROLES.assignments)
    assignments[-1] = RoleAssignment(assignments[0].agent_id, assignments[-1].role)
    with pytest.raises(AgentRoleError, match="one agent"):
        RoleRegistry(tuple(assignments))
    with pytest.raises(AgentRoleError, match="every declared"):
        RoleRegistry(DEFAULT_RESEARCH_ROLES.assignments[:-1])


def test_disagreement_and_safety_veto_force_review_or_hold():
    conflict = resolve_disagreement((opinion("a", "SUPPORT"), opinion("b", "OPPOSE")),
                                    decision_at_utc=AT, frozen_market_data_sha256=())
    assert conflict["status"] == "HUMAN_REVIEW"
    assert conflict["reason"] == "SPECIALIST_STANCES_DISAGREE"
    unsafe = resolve_disagreement((opinion("a", "SUPPORT"), opinion("risk", "SUPPORT", veto=True)),
                                  decision_at_utc=AT, frozen_market_data_sha256=())
    assert unsafe["status"] == "HOLD"
    assert unsafe["physical_order_authorized"] is False


def test_five_agent_consensus_without_new_market_data_adds_zero_evidence():
    opinions = tuple(opinion(f"agent-{n}", "SUPPORT", data=(DATA_HASH,)) for n in range(5))
    result = resolve_disagreement(opinions, decision_at_utc=AT,
                                  frozen_market_data_sha256=(DATA_HASH,))
    assert result["status"] == "RESEARCH_ONLY"
    assert result["empirical_evidence_increment"] == 0
    assert result["new_market_data_sha256"] == []
    assert result["reason"] == "CONSENSUS_WITHOUT_NEW_MARKET_DATA_CONTRIBUTES_ZERO_EMPIRICAL_EVIDENCE"
    assert result["physical_order_authorized"] is False


def test_new_market_data_is_reported_separately_and_future_opinion_is_rejected():
    opinions = tuple(opinion(f"agent-{n}", "SUPPORT", data=(DATA_HASH,)) for n in range(5))
    result = resolve_disagreement(opinions, decision_at_utc=AT,
                                  frozen_market_data_sha256=(INPUT_HASH,))
    assert result["empirical_evidence_increment"] == 1
    assert result["new_market_data_sha256"] == [DATA_HASH]
    with pytest.raises(DisagreementError, match="future"):
        resolve_disagreement((opinion("future", "SUPPORT", at=AT.replace(hour=11)),),
                             decision_at_utc=AT, frozen_market_data_sha256=())


def test_mixed_frozen_inputs_never_get_averaged():
    altered = SpecialistOpinion("other", "SUPPORT", "c" * 64, AT,
                                ("evidence:shared",), (), False)
    result = resolve_disagreement((opinion("a", "SUPPORT"), altered),
                                  decision_at_utc=AT, frozen_market_data_sha256=())
    assert result["status"] == "HOLD"
    assert result["reason"] == "SPECIALISTS_USED_DIFFERENT_FROZEN_INPUTS"
    assert result["input_sha256"] is None
