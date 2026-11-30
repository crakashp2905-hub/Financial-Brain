from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from financial_brain.agents.contracts import EvidenceRef
from financial_brain.learning.baselines import FixedThresholdBaseline, NoTradeBaseline
from financial_brain.learning.matched_baseline import (
    MatchedBaselineError, run_matched_baseline_cohort,
)
from financial_brain.learning.pomdp import (
    DataHealth, PolicyAction, RealizedTransition, TradingObservation,
)


NOW = datetime(2026, 11, 27, 10, tzinfo=timezone.utc)
CAPITAL = Decimal("100000")


def observation(identifier, at, *, signal=0.02, holdings=None, cash=CAPITAL):
    return TradingObservation(
        identifier, at, {"return_5m": signal}, holdings or {}, cash, 0.0, (), 60,
        DataHealth.HEALTHY, {"uncertainty": 0.1},
        (EvidenceRef(identifier, "a" * 64, at, "matched-fixture"),),
    )


def policy_set():
    return {
        "NO_TRADE_V1": NoTradeBaseline(),
        "threshold-v1": FixedThresholdBaseline(
            "threshold-v1", "return_5m", 0.01, "NSE:INFY", Decimal(1),
        ),
    }


def common_stepper(state, choice):
    next_at = state.observed_at_utc + timedelta(minutes=1)
    step = 1 if state.observation_id.endswith("-next") else 0
    next_id = f"{state.observation_id}-next"
    holdings = ({"NSE:INFY": Decimal(1)} if choice.action is PolicyAction.ENTER_LONG
                else dict(state.holdings))
    cash = Decimal("99900") if holdings else CAPITAL
    following = observation(next_id, next_at, holdings=holdings, cash=cash)
    transition = RealizedTransition(
        state, choice, following, next_at,
        Decimal(5) if choice.action is PolicyAction.CLOSE_POSITION else Decimal(0),
        Decimal(1) if choice.action is not PolicyAction.ABSTAIN else Decimal(0),
        EvidenceRef("matched-paper-ledger", "b" * 64, next_at, "shared-simulator"),
    )
    return transition, step == 1


def test_matched_runner_reuses_same_episode_capital_information_and_paper_stepper():
    initial = observation("episode-1", NOW)
    report = run_matched_baseline_cohort(
        cohort_id="cohort-v1", policies=policy_set(), episodes=(initial,),
        portfolio_size_inr=CAPITAL, simulator_id="paper-sim-v1",
        unresolved_fill_policy_id="carry-open-position-to-session-close-v1",
        stepper=common_stepper, maximum_steps=3,
    )
    assert len(report.results) == 2
    assert {row.episode_id for row in report.results} == {"episode-1"}
    assert {row.result.simulator_id for row in report.results} == {"paper-sim-v1"}
    assert report.unresolved_fill_policy_id == "carry-open-position-to-session-close-v1"
    assert len(report.protocol_sha256) == 64


def test_matched_runner_rejects_different_starting_capital():
    initial = observation("episode-1", NOW, cash=Decimal("90000"))
    with pytest.raises(MatchedBaselineError, match="same declared capital"):
        run_matched_baseline_cohort(
            cohort_id="cohort-v1", policies=policy_set(), episodes=(initial,),
            portfolio_size_inr=CAPITAL, simulator_id="paper-sim-v1",
            unresolved_fill_policy_id="carry-v1", stepper=common_stepper, maximum_steps=2,
        )


def test_matched_runner_rejects_policy_dependent_market_information():
    initial = observation("episode-1", NOW)

    def leaking_stepper(state, choice):
        next_at = state.observed_at_utc + timedelta(minutes=1)
        signal = 0.02 if choice.action is PolicyAction.ENTER_LONG else 0.03
        following = observation(f"{state.observation_id}-next", next_at, signal=signal)
        transition = RealizedTransition(
            state, choice, following, next_at, Decimal(0), Decimal(0),
            EvidenceRef("receipt", "c" * 64, next_at, "shared-sim"),
        )
        terminal = state.observation_id.endswith("-next")
        return transition, terminal

    with pytest.raises(MatchedBaselineError, match="information diverged"):
        run_matched_baseline_cohort(
            cohort_id="cohort-v1", policies=policy_set(), episodes=(initial,),
            portfolio_size_inr=CAPITAL, simulator_id="paper-sim-v1",
            unresolved_fill_policy_id="carry-v1", stepper=leaking_stepper, maximum_steps=3,
        )
