from decimal import Decimal
import hashlib

import pytest

from financial_brain.learning.policy_improvement import (
    OutcomeScope,
    PolicyImprovementError,
    PolicySessionOutcome,
    evaluate_paired_policy_portfolio,
)
from financial_brain.learning.trajectory import TransitionEvidence


SESSIONS = ("2026-11-02", "2026-11-03", "2026-11-04")


def outcomes(values, evidence=TransitionEvidence.HISTORICAL_REPLAY, seed="a"):
    return tuple(
        PolicySessionOutcome(session, Decimal(value), hashlib.sha256(f"{seed}:{index}".encode()).hexdigest(), evidence)
        for index, (session, value) in enumerate(zip(SESSIONS, values, strict=True))
    )


def report(candidate=None, incumbent=None):
    return evaluate_paired_policy_portfolio(
        expected_sessions=SESSIONS,
        candidate=candidate or outcomes(("0.02", "0", "-0.01"), seed="a"),
        incumbent=incumbent or outcomes(("0.01", "0", "-0.02"), seed="b"),
        candidate_policy_sha256="1" * 64,
        incumbent_policy_sha256="2" * 64,
    )


def test_whole_portfolio_comparison_includes_cash_and_is_deterministic():
    result = report()
    assert result.sessions == 3
    assert result.candidate_compounded_net_return == Decimal("0.0098")
    assert result.incumbent_compounded_net_return == Decimal("-0.0102")
    assert result.paired_mean_return_difference == Decimal("0.02") / Decimal(3)
    assert result.paired_positive_session_fraction == Decimal(2) / Decimal(3)
    assert result.candidate_scope is OutcomeScope.HISTORICAL_REPLAY
    assert result.economic_improvement_observed is False
    assert result.deployment_eligible is False
    assert report().result_sha256 == result.result_sha256


def test_only_prospective_whole_session_evidence_can_be_called_observed_improvement():
    candidate = outcomes(("0.02", "0", "-0.01"), TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION, "c")
    incumbent = outcomes(("0.01", "0", "-0.02"), TransitionEvidence.INDEPENDENTLY_ATTESTED_FORWARD, "d")
    result = report(candidate, incumbent)
    assert result.candidate_scope is OutcomeScope.PROSPECTIVELY_OBSERVED
    assert result.incumbent_scope is OutcomeScope.PROSPECTIVELY_OBSERVED
    assert result.economic_improvement_observed is True
    assert result.deployment_eligible is False


def test_local_paper_and_simulator_do_not_count_as_prospective_improvement():
    paper = outcomes(("0.02", "0", "-0.01"), TransitionEvidence.LOCAL_PAPER, "e")
    replay = outcomes(("0.01", "0", "-0.02"), TransitionEvidence.LOCAL_PAPER, "f")
    result = report(paper, replay)
    assert result.candidate_scope is OutcomeScope.LOCAL_PAPER
    assert result.economic_improvement_observed is False


def test_missing_or_reordered_session_invalidates_paired_comparison():
    incomplete = tuple(PolicySessionOutcome(session, Decimal(value), hashlib.sha256(f"g:{index}".encode()).hexdigest(), TransitionEvidence.HISTORICAL_REPLAY) for index, (session, value) in enumerate(zip(SESSIONS[:2], ("0.02", "-0.01"), strict=True)))
    with pytest.raises(PolicyImprovementError, match="every expected session"):
        report(candidate=incomplete)
    swapped = (outcomes(("0.02", "0", "-0.01"), seed="h")[1],
               outcomes(("0.02", "0", "-0.01"), seed="h")[0],
               outcomes(("0.02", "0", "-0.01"), seed="h")[2])
    with pytest.raises(PolicyImprovementError, match="in order"):
        report(candidate=swapped)


def test_bad_hash_or_return_rejected():
    with pytest.raises(PolicyImprovementError, match="SHA-256"):
        PolicySessionOutcome("s", Decimal("0.01"), "bad", TransitionEvidence.HISTORICAL_REPLAY)
    with pytest.raises(PolicyImprovementError, match="above -100%"):
        PolicySessionOutcome("s", Decimal("-1"), "a" * 64, TransitionEvidence.HISTORICAL_REPLAY)

