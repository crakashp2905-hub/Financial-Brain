import pytest

from financial_brain.agents.permissions import (
    AgentPermissionError,
    WriteDomain,
    authorize_write,
    capabilities_for,
)


@pytest.mark.parametrize("actor", [
    "RESEARCH_AGENT", "HUMAN_RESEARCHER", "HYPOTHESIS_GENERATOR",
    "EXPERIMENT_EXECUTOR", "EVALUATOR", "RESEARCHER", "GENERATOR",
])
@pytest.mark.parametrize("domain", [WriteDomain.PAPER_PORTFOLIO, WriteDomain.RELEASE_POLICY])
def test_research_and_evaluation_actors_cannot_write_portfolio_or_release_policy(actor, domain):
    with pytest.raises(AgentPermissionError, match="cannot write"):
        authorize_write(actor, domain)


def test_paper_operator_is_limited_to_paper_portfolio_domain():
    authorize_write("PAPER_OPERATOR", WriteDomain.PAPER_PORTFOLIO)
    authorize_write("PAPER_OPERATOR", WriteDomain.LEARNING_STATE)
    assert capabilities_for("PAPER_OPERATOR") == frozenset({
        WriteDomain.LEARNING_STATE, WriteDomain.PAPER_PORTFOLIO,
    })
    with pytest.raises(AgentPermissionError):
        authorize_write("PAPER_OPERATOR", WriteDomain.RELEASE_POLICY)


def test_only_human_reviewer_has_release_policy_capability():
    authorize_write("HUMAN_REVIEWER", WriteDomain.RELEASE_POLICY)
    for actor in ("RESEARCH_AGENT", "EVALUATOR", "SYSTEM_SAFETY", "PAPER_OPERATOR", "unknown"):
        with pytest.raises(AgentPermissionError):
            authorize_write(actor, WriteDomain.RELEASE_POLICY)


def test_unknown_domains_and_actors_fail_closed():
    with pytest.raises(AgentPermissionError):
        authorize_write("RESEARCH_AGENT", "cash")  # type: ignore[arg-type]
    assert capabilities_for("unregistered-agent") == frozenset()
