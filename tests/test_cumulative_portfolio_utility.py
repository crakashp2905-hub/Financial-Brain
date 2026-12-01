from decimal import Decimal

import pytest

from financial_brain.learning.cumulative_utility import (
    CumulativeUtilityError,
    UtilityStep,
    score_cumulative_portfolio_utility,
)
from financial_brain.learning.outcome_vector import LearningOutcomeVector


def outcome(window, net, benchmark, violations=()):
    return LearningOutcomeVector(
        window, Decimal(net), Decimal("0"), Decimal(net), Decimal(benchmark), Decimal("0"),
        tuple(violations), Decimal("0.9"), True, True, True, "a" * 64,
    )


def step(index, window, net, benchmark, penalty="0", violations=()):
    return UtilityStep(index, outcome(window, net, benchmark, violations), Decimal(penalty))


def score(steps, expected=None):
    return score_cumulative_portfolio_utility(
        episode_id="episode-1", steps=tuple(steps),
        expected_step_count=len(steps) if expected is None else expected,
    )


def test_compounds_portfolio_and_benchmark_then_applies_explicit_penalties_once():
    result = score([
        step(0, "day-1", "0.10", "0.05", "0.01"),
        step(1, "cash-day", "0", "0.01", "0.02"),
    ])
    assert result.portfolio_wealth_multiple == Decimal("1.10")
    assert result.benchmark_wealth_multiple == Decimal("1.0605")
    assert result.cumulative_risk_penalty == Decimal("0.03")
    expected_log = (Decimal("1.10") / Decimal("1.0605")).ln()
    assert abs(result.cumulative_log_relative_wealth - expected_log) < Decimal("1e-25")
    assert abs(result.cumulative_utility - (result.cumulative_log_relative_wealth - Decimal("0.03"))) < Decimal("1e-25")
    assert result.reward_eligible is True
    assert len(result.record_sha256) == 64


def test_hard_constraint_violation_makes_episode_ineligible_even_if_profitable():
    result = score([step(0, "profitable-but-breached", "0.20", "0", violations=("MAX_DRAWDOWN",))])
    assert result.portfolio_wealth_multiple == Decimal("1.20")
    assert result.reward_eligible is False
    assert result.constraint_violations == ("0:MAX_DRAWDOWN",)


@pytest.mark.parametrize("steps, expected, message", [
    ([step(0, "only-one", "0", "0")], 2, "cash/no-trade"),
    ([step(1, "wrong-index", "0", "0")], 1, "contiguous"),
    ([step(0, "same", "0", "0"), step(1, "same", "0", "0")], 2, "unique portfolio window"),
])
def test_episode_coverage_and_identity_are_required(steps, expected, message):
    with pytest.raises(CumulativeUtilityError, match=message):
        score(steps, expected)


def test_penalties_and_returns_must_be_valid():
    with pytest.raises(CumulativeUtilityError, match="non-negative"):
        UtilityStep(0, outcome("w", "0", "0"), Decimal("-0.1"))
    with pytest.raises(CumulativeUtilityError, match="less than or equal"):
        score([step(0, "wipeout", "-1", "0")])
