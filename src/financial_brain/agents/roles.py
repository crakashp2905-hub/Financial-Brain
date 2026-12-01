"""Nonoverlapping research-role registry with least-authority defaults."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class AgentRole(StrEnum):
    MACRO_MARKET_RESEARCHER = "MACRO_MARKET_RESEARCHER"
    DATA_AUDITOR = "DATA_AUDITOR"
    STATISTICAL_REVIEWER = "STATISTICAL_REVIEWER"
    EXECUTION_ENGINEER = "EXECUTION_ENGINEER"
    RISK_CRITIC = "RISK_CRITIC"
    EXPERIMENT_REGISTRAR = "EXPERIMENT_REGISTRAR"


ROLE_DUTIES: dict[AgentRole, tuple[str, ...]] = {
    AgentRole.MACRO_MARKET_RESEARCHER: ("propose mechanisms", "identify market context"),
    AgentRole.DATA_AUDITOR: ("validate source provenance", "audit point-in-time availability"),
    AgentRole.STATISTICAL_REVIEWER: ("audit inference", "review multiplicity and calibration"),
    AgentRole.EXECUTION_ENGINEER: ("model fills and costs", "review order lifecycle simulations"),
    AgentRole.RISK_CRITIC: ("challenge exposure and loss limits", "veto unsafe paper candidates"),
    AgentRole.EXPERIMENT_REGISTRAR: ("freeze protocols", "record immutable experiment evidence"),
}


class AgentRoleError(ValueError):
    """Role assignments are incomplete, overlapping, or malformed."""


@dataclass(frozen=True, slots=True)
class RoleAssignment:
    agent_id: str
    role: AgentRole

    def __post_init__(self) -> None:
        if not isinstance(self.agent_id, str) or not self.agent_id.strip():
            raise AgentRoleError("agent_id must be nonempty")
        if not isinstance(self.role, AgentRole):
            raise AgentRoleError("role must be a declared AgentRole")


@dataclass(frozen=True, slots=True)
class RoleRegistry:
    assignments: tuple[RoleAssignment, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.assignments, tuple) or any(
                not isinstance(item, RoleAssignment) for item in self.assignments):
            raise AgentRoleError("assignments must be a tuple of RoleAssignment records")
        roles = [item.role for item in self.assignments]
        agents = [item.agent_id for item in self.assignments]
        if len(roles) != len(set(roles)):
            raise AgentRoleError("roles cannot be shared by multiple agents in a nonoverlapping registry")
        if len(agents) != len(set(agents)):
            raise AgentRoleError("one agent cannot hold multiple roles in a nonoverlapping registry")
        if set(roles) != set(AgentRole):
            raise AgentRoleError("registry must assign every declared research role exactly once")

    def agent_for(self, role: AgentRole) -> str:
        if not isinstance(role, AgentRole):
            raise AgentRoleError("role must be a declared AgentRole")
        return next(item.agent_id for item in self.assignments if item.role is role)

    def body(self) -> dict[str, object]:
        return {"schema": "fb.agent-role-registry.v1",
                "assignments": [{"agent_id": item.agent_id, "role": item.role.value,
                                 "duties": list(ROLE_DUTIES[item.role]),
                                 "may_authorize_physical_orders": False}
                                for item in sorted(self.assignments, key=lambda row: row.role.value)]}


DEFAULT_RESEARCH_ROLES = RoleRegistry((
    RoleAssignment("research-macro-market", AgentRole.MACRO_MARKET_RESEARCHER),
    RoleAssignment("audit-data-provenance", AgentRole.DATA_AUDITOR),
    RoleAssignment("review-statistical-inference", AgentRole.STATISTICAL_REVIEWER),
    RoleAssignment("engineer-paper-execution", AgentRole.EXECUTION_ENGINEER),
    RoleAssignment("critic-portfolio-risk", AgentRole.RISK_CRITIC),
    RoleAssignment("register-experiments", AgentRole.EXPERIMENT_REGISTRAR),
))
