"""Sequential portfolio-wealth utility for validated learning episodes."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

from financial_brain.learning.outcome_vector import LearningOutcomeVector


class CumulativeUtilityError(ValueError):
    """Episode outcomes are invalid or not safe to score as a reward."""


def _decimal(value: Decimal | str | int, name: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise CumulativeUtilityError(f"{name} must be decimal") from exc
    if not result.is_finite():
        raise CumulativeUtilityError(f"{name} must be finite")
    return result


@dataclass(frozen=True, slots=True)
class UtilityStep:
    step_index: int
    outcome: LearningOutcomeVector
    risk_penalty: Decimal

    def __post_init__(self) -> None:
        if type(self.step_index) is not int or self.step_index < 0:
            raise CumulativeUtilityError("step index must be a non-negative integer")
        if not isinstance(self.outcome, LearningOutcomeVector):
            raise CumulativeUtilityError("utility step requires a validated learning outcome vector")
        penalty = _decimal(self.risk_penalty, "risk penalty")
        if penalty < 0:
            raise CumulativeUtilityError("risk penalty must be non-negative")
        if self.outcome.net_return <= -1 or self.outcome.matched_benchmark_return <= -1:
            raise CumulativeUtilityError("step return cannot be less than or equal to -100%")
        object.__setattr__(self, "risk_penalty", penalty)


@dataclass(frozen=True, slots=True)
class CumulativePortfolioUtility:
    episode_id: str
    step_count: int
    portfolio_wealth_multiple: Decimal
    benchmark_wealth_multiple: Decimal
    cumulative_log_relative_wealth: Decimal
    cumulative_risk_penalty: Decimal
    cumulative_utility: Decimal
    constraint_violations: tuple[str, ...]
    reward_eligible: bool
    return_source: str
    record_sha256: str


def score_cumulative_portfolio_utility(*, episode_id: str, steps: tuple[UtilityStep, ...],
                                       expected_step_count: int,
                                       return_source: str = "FLOW_ADJUSTED_PORTFOLIO_OUTCOME") -> CumulativePortfolioUtility:
    """Compound every portfolio interval, including explicit zero-return cash intervals.

    Utility is log(cumulative net portfolio wealth / cumulative matched benchmark
    wealth) less one explicit risk penalty per step. It is diagnostic only until
    the caller's hard risk gate passes. The API has no trade win-rate or average
    trade P&L inputs by design.
    """
    if not isinstance(episode_id, str) or not episode_id.strip():
        raise CumulativeUtilityError("episode ID is required")
    if type(expected_step_count) is not int or expected_step_count <= 0:
        raise CumulativeUtilityError("expected step count must be a positive integer")
    if len(steps) != expected_step_count:
        raise CumulativeUtilityError("complete episode coverage is required; include cash/no-trade intervals")
    if not isinstance(return_source, str) or not return_source.strip():
        raise CumulativeUtilityError("return source label is required")
    if tuple(step.step_index for step in steps) != tuple(range(expected_step_count)):
        raise CumulativeUtilityError("steps must be contiguous, ordered, and unique from index zero")
    if len({step.outcome.window_id for step in steps}) != expected_step_count:
        raise CumulativeUtilityError("each episode step must have a unique portfolio window")

    with localcontext() as context:
        context.prec = 34
        portfolio = Decimal(1)
        benchmark = Decimal(1)
        penalties = Decimal(0)
        violations: list[str] = []
        for step in steps:
            portfolio *= Decimal(1) + step.outcome.net_return
            benchmark *= Decimal(1) + step.outcome.matched_benchmark_return
            penalties += step.risk_penalty
            violations.extend(
                f"{step.step_index}:{violation}" for violation in step.outcome.constraint_violation_ids
            )
        if portfolio <= 0 or benchmark <= 0:
            raise CumulativeUtilityError("cumulative portfolio and benchmark wealth must stay positive")
        relative_log = (portfolio / benchmark).ln()
        utility = relative_log - penalties

    body: dict[str, Any] = {
        "schema": "fb.learning.cumulative_portfolio_utility.v1",
        "episode_id": episode_id,
        "step_count": len(steps),
        "window_ids": [step.outcome.window_id for step in steps],
        "portfolio_wealth_multiple": str(portfolio),
        "benchmark_wealth_multiple": str(benchmark),
        "cumulative_log_relative_wealth": str(relative_log),
        "cumulative_risk_penalty": str(penalties),
        "cumulative_utility": str(utility),
        "constraint_violations": violations,
        "reward_eligible": not violations,
        "return_source": return_source,
        "risk_penalty_applied_once_per_step": True,
        "cash_and_no_trade_steps_included": True,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode()).hexdigest()
    return CumulativePortfolioUtility(
        episode_id, len(steps), portfolio, benchmark, relative_log, penalties, utility,
        tuple(violations), not violations, return_source, digest,
    )
