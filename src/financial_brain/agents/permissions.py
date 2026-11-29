"""Capability checks for writes performed by Financial-Brain agents.

This is an application-level guard for agent adapters. It is not an OS sandbox;
untrusted agents must still run in a separately restricted process/container.
"""
from __future__ import annotations

from enum import StrEnum


class AgentPermissionError(PermissionError):
    """An agent attempted a write outside its declared capability boundary."""


class WriteDomain(StrEnum):
    LEARNING_STATE = "learning_state"
    RESEARCH_EVIDENCE = "research_evidence"
    PAPER_PORTFOLIO = "paper_portfolio"
    RELEASE_POLICY = "release_policy"


_CAPABILITIES: dict[str, frozenset[WriteDomain]] = {
    "RESEARCH_AGENT": frozenset({WriteDomain.LEARNING_STATE, WriteDomain.RESEARCH_EVIDENCE}),
    "HUMAN_RESEARCHER": frozenset({WriteDomain.LEARNING_STATE, WriteDomain.RESEARCH_EVIDENCE}),
    "HYPOTHESIS_GENERATOR": frozenset({WriteDomain.LEARNING_STATE, WriteDomain.RESEARCH_EVIDENCE}),
    "EXPERIMENT_EXECUTOR": frozenset({WriteDomain.LEARNING_STATE, WriteDomain.RESEARCH_EVIDENCE}),
    "EVALUATOR": frozenset({WriteDomain.LEARNING_STATE, WriteDomain.RESEARCH_EVIDENCE}),
    "RESEARCHER": frozenset({WriteDomain.RESEARCH_EVIDENCE}),
    "GENERATOR": frozenset({WriteDomain.RESEARCH_EVIDENCE}),
    "PAPER_OPERATOR": frozenset({WriteDomain.LEARNING_STATE, WriteDomain.PAPER_PORTFOLIO}),
    "SYSTEM_SAFETY": frozenset({WriteDomain.LEARNING_STATE, WriteDomain.RESEARCH_EVIDENCE,
                                WriteDomain.PAPER_PORTFOLIO}),
    "HUMAN_REVIEWER": frozenset({
        WriteDomain.LEARNING_STATE, WriteDomain.RESEARCH_EVIDENCE,
        WriteDomain.PAPER_PORTFOLIO, WriteDomain.RELEASE_POLICY,
    }),
}


def authorize_write(actor_type: str, domain: WriteDomain) -> None:
    """Fail closed unless the actor has the requested write capability."""
    if not isinstance(actor_type, str) or not isinstance(domain, WriteDomain):
        raise AgentPermissionError("actor type and a known write domain are required")
    if domain not in _CAPABILITIES.get(actor_type, frozenset()):
        raise AgentPermissionError(f"{actor_type} cannot write {domain.value}")


def capabilities_for(actor_type: str) -> frozenset[WriteDomain]:
    """Return the immutable allowlist for a known actor type, or an empty set."""
    return _CAPABILITIES.get(actor_type, frozenset())
