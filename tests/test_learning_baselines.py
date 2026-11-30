from datetime import datetime, timedelta, timezone
from decimal import Decimal

from financial_brain.agents.contracts import EvidenceRef
from financial_brain.learning.baselines import (
    BroadMarketBuyHoldBaseline,
    FixedThresholdBaseline,
    MomentumEntryBaseline,
    NoTradeBaseline,
    VolatilityScaledBuyHoldBaseline,
    run_baseline_episode,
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
