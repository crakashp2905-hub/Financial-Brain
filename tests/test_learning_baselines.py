from datetime import datetime, timedelta, timezone
from decimal import Decimal

from financial_brain.agents.contracts import EvidenceRef
from financial_brain.learning.baselines import (
    BuyHoldSellStopBaseline,
    BroadMarketBuyHoldBaseline,
    FixedThresholdBaseline,
    MomentumEntryBaseline,
    NoTradeBaseline,
    ThresholdedForecastBaseline,
    VolatilityScaledBuyHoldBaseline,
    run_admissible_threshold_episode,
    run_baseline_episode,
)
from financial_brain.kernel.trade_admissibility import (
    DecisionReason, DecisionState, TradeDecision,
)
from financial_brain.learning.pomdp import (
    DataHealth,
    PolicyAction,
    RealizedTransition,
    TradingObservation,
)


NOW = datetime(2026, 11, 27, 10, tzinfo=timezone.utc)


def obs(identifier, at, feature=0.0):
    return TradingObservation(
        identifier, at, {"return_5m": feature}, {}, Decimal("100000"), 0.0, (), 60,
        DataHealth.HEALTHY, {"uncertainty": 0.1},
        (EvidenceRef(identifier, "a" * 64, at, "fixture-observation"),))


def stepper_for(evidence):
    seen = []

    def stepper(state, choice):
        seen.append(choice.action)
        next_state = obs(f"next-{len(seen)}", state.observed_at_utc + timedelta(minutes=1), 0.01)
        reward = Decimal("4") if choice.action is PolicyAction.ENTER_LONG else Decimal(0)
        cost = Decimal("1") if choice.action is PolicyAction.ENTER_LONG else Decimal(0)
        transition = RealizedTransition(
            state, choice, next_state, next_state.observed_at_utc, reward, cost,
            EvidenceRef("settled-ledger-reward", "b" * 64, next_state.observed_at_utc, evidence))
        return transition, True

    return seen, stepper


def test_no_trade_and_fixed_rule_baselines_share_the_same_simulator_stepper():
    initial = obs("initial", NOW, feature=0.02)
    seen, stepper = stepper_for("shared-simulator")
    no_trade = run_baseline_episode(
        policy=NoTradeBaseline(), simulator_id="sim-v1", initial_observation=initial,
        stepper=stepper, maximum_steps=1)
    threshold = FixedThresholdBaseline("return-threshold-v1", "return_5m", 0.01,
                                       "NSE:INFY", Decimal(1))
    fixed = run_baseline_episode(
        policy=threshold, simulator_id="sim-v1", initial_observation=initial,
        stepper=stepper, maximum_steps=1)
    assert no_trade.simulator_id == fixed.simulator_id == "sim-v1"
    assert no_trade.net_reward_inr == Decimal(0)
    assert fixed.net_reward_inr == Decimal(3)
    assert seen == [PolicyAction.ABSTAIN, PolicyAction.ENTER_LONG]
    assert no_trade.result_sha256 != fixed.result_sha256


def test_fixed_rule_abstains_when_its_point_in_time_feature_is_missing():
    policy = FixedThresholdBaseline("threshold-v1", "absent", 0.01, "NSE:INFY", Decimal(1))
    choice = policy.choose(obs("initial", NOW))
    assert choice.action is PolicyAction.ABSTAIN
    assert choice.reason_code == "FIXED_RULE_FEATURE_UNAVAILABLE"


def test_requested_baseline_set_has_cash_market_momentum_vol_scaled_and_fixed_rule():
    initial = obs("initial", NOW, feature=0.02)
    market = BroadMarketBuyHoldBaseline("NSE:NIFTY50", Decimal(1))
    momentum = MomentumEntryBaseline("NSE:INFY", "return_5m", 0.01, Decimal(1))
    scaled = VolatilityScaledBuyHoldBaseline(
        "NSE:INFY", "price", "volatility", Decimal("100000"), 0.2,
    )
    assert NoTradeBaseline().choose(initial).action is PolicyAction.ABSTAIN
    assert market.choose(initial).instrument_id == "NSE:NIFTY50"
    assert momentum.choose(initial).action is PolicyAction.ENTER_LONG
    vol_observation = TradingObservation(
        "vol", NOW, {"price": 1000.0, "volatility": 0.2}, {}, Decimal("100000"), 0.0, (), 60,
        DataHealth.HEALTHY, {"uncertainty": 0.1},
        (EvidenceRef("vol", "a" * 64, NOW, "fixture-volatility"),),
    )
    vol_choice = scaled.choose(vol_observation)
    assert vol_choice.action is PolicyAction.ENTER_LONG
    assert vol_choice.quantity == Decimal(100)
    assert FixedThresholdBaseline("fixed", "return_5m", 0.01, "NSE:INFY", Decimal(1)).choose(
        initial).action is PolicyAction.ENTER_LONG


def test_thresholded_forecast_uses_full_typed_paper_admissibility_before_entry():
    observation = TradingObservation(
        "forecast", NOW, {"p_up": 0.8}, {}, Decimal("100000"), 0.0, (), 60,
        DataHealth.HEALTHY, {"uncertainty": 0.1},
        (EvidenceRef("forecast", "a" * 64, NOW, "calibrated-forecast"),),
    )
    policy = ThresholdedForecastBaseline("p_up", "NSE:INFY", 0.7, Decimal(1))
    calls = []

    def stepper(state, choice):
        calls.append(choice)
        following = obs("next", state.observed_at_utc + timedelta(minutes=1), feature=0.0)
        transition = RealizedTransition(
            state, choice, following, following.observed_at_utc,
            Decimal("5") if choice.action is PolicyAction.ENTER_LONG else Decimal(0),
            Decimal("1") if choice.action is PolicyAction.ENTER_LONG else Decimal(0),
            EvidenceRef("settled-net-reward", "b" * 64, following.observed_at_utc, "paper-fill-ledger"),
        )
        return transition, True

    admitted = run_admissible_threshold_episode(
        policy=policy, simulator_id="paper-sim", initial_observation=observation,
        stepper=stepper,
        admissibility_gate=lambda _obs, _choice: TradeDecision(
            DecisionState.TRADE, (), "c" * 64, Decimal("100"), Decimal(0), "d" * 64, False,
        ), maximum_steps=1,
    )
    assert calls[0].action is PolicyAction.ENTER_LONG
    assert admitted.net_reward_inr == Decimal(4)
    assert "THRESHOLDED_FORECAST_RISK_GATED" in admitted.baseline_id


def test_forecast_baseline_falls_back_to_cash_when_any_admissibility_gate_fails():
    observation = TradingObservation(
        "forecast", NOW, {"p_up": 0.95}, {}, Decimal("100000"), 0.0, (), 60,
        DataHealth.HEALTHY, {"uncertainty": 0.1},
        (EvidenceRef("forecast", "a" * 64, NOW, "calibrated-forecast"),),
    )
    policy = ThresholdedForecastBaseline("p_up", "NSE:INFY", 0.7, Decimal(1))
    choices = []

    def stepper(state, choice):
        choices.append(choice)
        following = obs("next", state.observed_at_utc + timedelta(minutes=1))
        transition = RealizedTransition(
            state, choice, following, following.observed_at_utc, Decimal(0), Decimal(0),
            EvidenceRef("cash-session", "b" * 64, following.observed_at_utc, "paper-ledger"),
        )
        return transition, True

    result = run_admissible_threshold_episode(
        policy=policy, simulator_id="paper-sim", initial_observation=observation,
        stepper=stepper,
        admissibility_gate=lambda _obs, _choice: TradeDecision(
            DecisionState.CASH, (DecisionReason.EXECUTION_NOT_FEASIBLE,), "c" * 64,
            None, Decimal(0), None, False,
        ), maximum_steps=1,
    )
    assert choices[0].action is PolicyAction.ABSTAIN
    assert choices[0].reason_code == "RISK_GATE_DENIED_EXECUTION_NOT_FEASIBLE"
    assert result.net_reward_inr == Decimal(0)


def test_buy_hold_sell_baseline_applies_frozen_threshold_stop_target_and_time_exits():
    policy = BuyHoldSellStopBaseline(
        "fixed-exit-v1", "NSE:INFY", "score", "price", "entry_price", "held_bars",
        0.7, 0.3, Decimal(2), "position-1", 0.05, 0.10, 8,
    )

    def state(identifier, *, score, holding=Decimal(0), price=100.0, entry=100.0, bars=0):
        return TradingObservation(
            identifier, NOW, {"score": score, "price": price, "entry_price": entry,
                              "held_bars": bars}, {"NSE:INFY": holding}, Decimal("100000"),
            0.0, (), 60, DataHealth.HEALTHY, {"uncertainty": 0.1},
            (EvidenceRef(identifier, "a" * 64, NOW, "fixed-exit-fixture"),),
        )

    assert policy.choose(state("cash", score=0.5)).reason_code == "CASH_BELOW_BUY_THRESHOLD"
    entry = policy.choose(state("buy", score=0.8))
    assert entry.action is PolicyAction.ENTER_LONG
    assert entry.quantity == Decimal(2)
    stop = policy.choose(state("stop", score=0.8, holding=Decimal(2), price=95.0, bars=1))
    target = policy.choose(state("target", score=0.8, holding=Decimal(2), price=110.0, bars=1))
    time_stop = policy.choose(state("time", score=0.8, holding=Decimal(2), price=100.0, bars=8))
    sell = policy.choose(state("sell", score=0.2, holding=Decimal(2), price=100.0, bars=1))
    assert [stop.reason_code, target.reason_code, time_stop.reason_code, sell.reason_code] == [
        "FIXED_STOP_LOSS", "FIXED_TAKE_PROFIT", "FIXED_TIME_STOP", "SELL_THRESHOLD_MET",
    ]
    for observation, choice in ((state("stop-check", score=0.8, holding=Decimal(2), price=95.0, bars=1), stop),
                                (state("target-check", score=0.8, holding=Decimal(2), price=110.0, bars=1), target),
                                (state("time-check", score=0.8, holding=Decimal(2), bars=8), time_stop),
                                (state("sell-check", score=0.2, holding=Decimal(2), bars=1), sell)):
        choice.validate_for(observation)


def test_buy_hold_sell_baseline_runs_entry_and_exit_through_shared_stepper():
    policy = BuyHoldSellStopBaseline(
        "fixed-exit-v1", "NSE:INFY", "score", "price", "entry_price", "held_bars",
        0.7, 0.3, Decimal(2), "position-1", 0.05, 0.10, 8,
    )
    initial = TradingObservation(
        "entry-state", NOW,
        {"score": 0.8, "price": 100.0, "entry_price": 100.0, "held_bars": 0},
        {}, Decimal("100000"), 0.0, (), 60, DataHealth.HEALTHY, {"uncertainty": 0.1},
        (EvidenceRef("entry-state", "a" * 64, NOW, "fixed-exit-fixture"),),
    )
    seen = []

    def stepper(state, choice):
        seen.append(choice)
        next_at = state.observed_at_utc + timedelta(minutes=1)
        if choice.action is PolicyAction.ENTER_LONG:
            following = TradingObservation(
                "target-state", next_at,
                {"score": 0.8, "price": 110.0, "entry_price": 100.0, "held_bars": 1},
                {"NSE:INFY": Decimal(2)}, Decimal("99800"), 0.0, (), 60,
                DataHealth.HEALTHY, {"uncertainty": 0.1},
                (EvidenceRef("target-state", "b" * 64, next_at, "fixed-exit-fixture"),),
            )
        else:
            following = TradingObservation(
                "closed-state", next_at, state.market_features, {}, Decimal("100020"),
                0.0, (), 60, DataHealth.HEALTHY, {"uncertainty": 0.1},
                (EvidenceRef("closed-state", "c" * 64, next_at, "fixed-exit-fixture"),),
            )
        transition = RealizedTransition(
            state, choice, following, next_at,
            Decimal("25") if choice.action is PolicyAction.CLOSE_POSITION else Decimal(0),
            Decimal("5") if choice.action is not PolicyAction.ABSTAIN else Decimal(0),
            EvidenceRef("settled-ledger-reward", "d" * 64, next_at, "shared-paper-simulator"),
        )
        return transition, choice.action is PolicyAction.CLOSE_POSITION

    result = run_baseline_episode(
        policy=policy, simulator_id="shared-paper-sim-v1", initial_observation=initial,
        stepper=stepper, maximum_steps=2,
    )
    assert result.terminal
    assert result.simulator_id == "shared-paper-sim-v1"
    assert result.net_reward_inr == Decimal("15")
    assert [row.reason_code for row in seen] == ["BUY_THRESHOLD_MET", "FIXED_TAKE_PROFIT"]
