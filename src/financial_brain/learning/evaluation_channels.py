"""Separate observed logged-action evaluation from simulator counterfactual rollouts."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, timezone
from decimal import Decimal

from .discrete_trading_env import (
    DiscreteAction, DiscreteMarketQuote, DiscretePaperEnvironment,
    DiscreteTradingConfig,
)
from .trajectory import Transition, TransitionEvidence, TransitionRewardEligibility


class EvaluationChannelError(ValueError):
    """Evaluation inputs mix evidence channels or violate their time/rights gates."""


@dataclass(frozen=True, slots=True)
class LoggedActionEvaluation:
    channel: str
    decision_count: int
    action_counts: dict[str, int]
    observed_reward_sum: float
    observed_reward_mean: float
    transition_hashes: tuple[str, ...]
    eligibility_hashes: tuple[str, ...]
    report_sha256: str


@dataclass(frozen=True, slots=True)
class SimulatorCounterfactualRollout:
    channel: str
    instrument_id: str
    decision_count: int
    initial_equity: Decimal
    final_equity: Decimal
    net_pnl: Decimal
    transaction_costs: Decimal
    maximum_drawdown_fraction: Decimal
    step_receipts: tuple[str, ...]
    report_sha256: str


def evaluate_logged_actions(
    transitions: tuple[Transition, ...], *,
    reward_eligibility: tuple[TransitionRewardEligibility, ...],
    as_of: date,
) -> LoggedActionEvaluation:
    """Summarize mature outcomes for the actions actually recorded in the log."""
    if not isinstance(transitions, tuple) or not transitions or any(
        not isinstance(row, Transition) for row in transitions
    ):
        raise EvaluationChannelError("logged-action evaluation requires typed transitions")
    if not isinstance(reward_eligibility, tuple) or any(
        not isinstance(row, TransitionRewardEligibility) for row in reward_eligibility
    ):
        raise EvaluationChannelError("logged-action evaluation requires rights/quote receipts")
    if not isinstance(as_of, date):
        raise EvaluationChannelError("logged-action as-of date is required")
    by_decision = {row.decision_id: row for row in reward_eligibility}
    if len(by_decision) != len(reward_eligibility) or set(by_decision) != {
        row.decision_id for row in transitions
    }:
        raise EvaluationChannelError("every logged decision needs exactly one eligibility receipt")
    ordered = tuple(sorted(transitions, key=lambda row: (
        row.action_decision_ts, row.decision_id,
    )))
    if len({row.decision_id for row in ordered}) != len(ordered):
        raise EvaluationChannelError("logged decision IDs must be unique")
    if any(row.evidence in {TransitionEvidence.SYNTHETIC_STRESS,
                            TransitionEvidence.DETERMINISTIC_FIXTURE} for row in ordered):
        raise EvaluationChannelError("fixture/synthetic outcomes are not logged market evaluations")
    for row in ordered:
        receipt = by_decision[row.decision_id]
        if receipt.transition_sha256 != row.row_sha256 or not receipt.eligible:
            raise EvaluationChannelError("logged outcome lacks a matching eligible receipt")
        if (row.reward is None or row.reward_matured_at is None
                or row.reward_matured_at.date() > as_of):
            raise EvaluationChannelError("logged reward must be resolved and mature by as-of date")
        if row.chosen_action not in row.eligible_actions:
            raise EvaluationChannelError("logged behavior action is outside recorded feasible support")
    action_counts: dict[str, int] = {}
    for row in ordered:
        action_counts[row.chosen_action] = action_counts.get(row.chosen_action, 0) + 1
    rewards = [float(row.reward) for row in ordered if row.reward is not None]
    transition_hashes = tuple(row.row_sha256 for row in ordered)
    eligibility_hashes = tuple(by_decision[row.decision_id].report_sha256 for row in ordered)
    body = {
        "schema": "fb.learning.logged_action_evaluation.v1",
        "channel": "OBSERVED_LOGGED_ACTIONS_ONLY", "as_of": as_of.isoformat(),
        "decision_count": len(ordered), "action_counts": action_counts,
        "observed_reward_sum": sum(rewards), "observed_reward_mean": sum(rewards) / len(rewards),
        "transition_hashes": transition_hashes,
        "eligibility_hashes": eligibility_hashes,
    }
    digest = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return LoggedActionEvaluation(
        "OBSERVED_LOGGED_ACTIONS_ONLY", len(ordered), action_counts,
        sum(rewards), sum(rewards) / len(rewards),
        transition_hashes, eligibility_hashes, digest,
    )


def run_simulator_counterfactual_rollout(
    *, instrument_id: str, config: DiscreteTradingConfig, initial_mark: Decimal,
    quotes: tuple[DiscreteMarketQuote, ...], actions: tuple[DiscreteAction, ...],
) -> SimulatorCounterfactualRollout:
    """Run a fixed action sequence only through the simulator, never logged outcomes."""
    if (not isinstance(quotes, tuple) or not quotes
            or any(not isinstance(quote, DiscreteMarketQuote) for quote in quotes)):
        raise EvaluationChannelError("simulator channel accepts a nonempty tuple of market quotes")
    if (not isinstance(actions, tuple) or len(actions) != len(quotes)
            or any(not isinstance(action, DiscreteAction) for action in actions)):
        raise EvaluationChannelError("simulator action sequence must align exactly with quotes")
    if any(quote.instrument_id != instrument_id for quote in quotes):
        raise EvaluationChannelError("simulator quote instruments must match the rollout instrument")
    if any(later.available_at < earlier.available_at for earlier, later in zip(quotes, quotes[1:])):
        raise EvaluationChannelError("simulator quote availability must be chronological")
    environment = DiscretePaperEnvironment(
        instrument_id=instrument_id, config=config, initial_mark=initial_mark,
    )
    initial_equity = environment.state.equity
    results = tuple(environment.step(action, quote, decision_at=quote.available_at)
                    for action, quote in zip(actions, quotes, strict=True))
    final_equity = environment.state.equity
    costs = sum((result.transaction_costs for result in results), Decimal(0))
    peak = initial_equity
    maximum_drawdown = Decimal(0)
    for result in results:
        peak = max(peak, result.after.equity)
        drawdown = (peak - result.after.equity) / peak if peak > 0 else Decimal(0)
        maximum_drawdown = max(maximum_drawdown, drawdown)
    net = final_equity - initial_equity
    receipts = tuple(result.receipt_sha256 for result in results)
    body = {
        "schema": "fb.learning.simulator_counterfactual_rollout.v1",
        "channel": "SIMULATOR_COUNTERFACTUAL_ONLY", "instrument_id": instrument_id,
        "decision_count": len(results), "initial_equity": str(initial_equity),
        "final_equity": str(final_equity), "net_pnl": str(net),
        "transaction_costs": str(costs), "maximum_drawdown_fraction": str(maximum_drawdown),
        "quote_hashes": [_quote_digest(quote) for quote in quotes],
        "step_receipts": receipts,
    }
    digest = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return SimulatorCounterfactualRollout(
        "SIMULATOR_COUNTERFACTUAL_ONLY", instrument_id, len(results), initial_equity,
        final_equity, net, costs, maximum_drawdown, receipts, digest,
    )


def _quote_digest(quote: DiscreteMarketQuote) -> str:
    body = {
        "instrument_id": quote.instrument_id, "bid": str(quote.bid), "ask": str(quote.ask),
        "exchange_at": quote.exchange_at.astimezone(timezone.utc).isoformat(),
        "received_at": quote.received_at.astimezone(timezone.utc).isoformat(),
        "available_at": quote.available_at.astimezone(timezone.utc).isoformat(),
        "source_event_sha256": quote.source_event_sha256,
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


__all__ = ["EvaluationChannelError", "LoggedActionEvaluation",
           "SimulatorCounterfactualRollout", "evaluate_logged_actions",
           "run_simulator_counterfactual_rollout"]
