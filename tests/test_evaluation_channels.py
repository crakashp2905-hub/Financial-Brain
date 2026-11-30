from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json

import pytest

from financial_brain.learning.discrete_trading_env import (
    DiscreteAction, DiscreteMarketQuote, DiscreteTradingConfig,
)
from financial_brain.learning.evaluation_channels import (
    EvaluationChannelError,
    LoggedActionEvaluation,
    SimulatorCounterfactualRollout,
    evaluate_logged_actions,
    run_simulator_counterfactual_rollout,
)
from financial_brain.learning.trajectory import (
    EpisodeKey, PropensityStatus, RewardHorizonSpec, RewardHorizonUnit,
    Transition, TransitionEvidence, TransitionRewardEligibility,
)


START = datetime(2026, 11, 30, 4, 15, tzinfo=timezone.utc)


def transition(index, *, evidence=TransitionEvidence.LOCAL_PAPER):
    decided = START + timedelta(minutes=index)
    return Transition(
        EpisodeKey("evaluation-v1", "NSE:INFY", f"session-{index}", "policy",
                   "logged-v1", "paper", f"episode-{index}"),
        f"d-{index}", decided, decided, decided + timedelta(seconds=1),
        {"signal": float(index)}, ("CASH", "LONG"), "LONG" if index else "CASH",
        PropensityStatus.UNAVAILABLE, None, "RESOLVED", None, float(index + 1),
        {"signal": float(index + 1)}, decided + timedelta(seconds=10), True,
        evidence, "a" * 64, f"{index + 1:064x}",
        reward_horizon=RewardHorizonSpec("one-session", RewardHorizonUnit.EXCHANGE_SESSION,
                                         1, 1, "SESSION_CLOSE"),
        reward_elapsed_units=1, reward_resolution_event="SESSION_CLOSE",
        reward_matured_at=decided + timedelta(seconds=10),
    )


def eligibility(row):
    payload = json.dumps({
        "decision_id": row.decision_id, "transition_sha256": row.row_sha256,
        "eligible": True, "blockers": [], "observed_quote_coverage": 1.0,
        "quote_evidence_sha256": "f" * 64,
    }, sort_keys=True, separators=(",", ":")).encode()
    return TransitionRewardEligibility(row.decision_id, row.row_sha256, True, (), 1.0,
                                       "f" * 64, payload, hashlib.sha256(payload).hexdigest())


def quote(index, price):
    timestamp = START + timedelta(seconds=index)
    return DiscreteMarketQuote(
        "NSE:INFY", Decimal(str(price - 0.05)), Decimal(str(price + 0.05)),
        timestamp, timestamp, timestamp, "simulator-fixture", f"{index + 11:064x}",
    )


def test_logged_action_channel_summarizes_only_observed_transitions():
    rows = (transition(0), transition(1))
    report = evaluate_logged_actions(
        rows, reward_eligibility=tuple(eligibility(row) for row in rows),
        as_of=date(2026, 12, 1),
    )
    assert isinstance(report, LoggedActionEvaluation)
    assert report.channel == "OBSERVED_LOGGED_ACTIONS_ONLY"
    assert report.action_counts == {"CASH": 1, "LONG": 1}
    assert report.observed_reward_sum == pytest.approx(3.0)
    assert report.decision_count == 2


def test_simulator_channel_runs_counterfactual_actions_on_same_quote_path():
    quotes = (quote(0, 100), quote(1, 101), quote(2, 102))
    result = run_simulator_counterfactual_rollout(
        instrument_id="NSE:INFY", config=DiscreteTradingConfig(
            initial_cash=Decimal("10000"), maximum_position_fraction=Decimal("0.5"),
            maximum_quote_age_seconds=2,
        ), initial_mark=Decimal("100"), quotes=quotes,
        actions=(DiscreteAction.ENTER, DiscreteAction.HOLD, DiscreteAction.EXIT),
    )
    assert isinstance(result, SimulatorCounterfactualRollout)
    assert result.channel == "SIMULATOR_COUNTERFACTUAL_ONLY"
    assert result.decision_count == 3
    assert result.final_equity > result.initial_equity
    assert result.transaction_costs > 0
    assert len(result.step_receipts) == 3


def test_channels_reject_each_others_inputs_and_logged_fixture_results():
    rows = (transition(0, evidence=TransitionEvidence.DETERMINISTIC_FIXTURE),)
    with pytest.raises(EvaluationChannelError, match="fixture/synthetic"):
        evaluate_logged_actions(
            rows, reward_eligibility=(eligibility(rows[0]),), as_of=date(2026, 12, 1),
        )
    with pytest.raises(EvaluationChannelError, match="market quotes"):
        run_simulator_counterfactual_rollout(
            instrument_id="NSE:INFY", config=DiscreteTradingConfig(Decimal("10000")),
            initial_mark=Decimal("100"), quotes=tuple(rows), actions=(DiscreteAction.CASH,),
        )
    with pytest.raises(EvaluationChannelError, match="typed transitions"):
        evaluate_logged_actions((), reward_eligibility=(), as_of=date(2026, 12, 1))

