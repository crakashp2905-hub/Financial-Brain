"""Deterministic no-trade and fixed-rule policy baselines for a shared stepper."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable, Protocol

from financial_brain.learning.pomdp import (
    PolicyAction,
    PolicyChoice,
    RealizedTransition,
    TradingObservation,
)
from financial_brain.kernel.trade_admissibility import DecisionState, TradeDecision


class BaselineError(ValueError):
    """Baseline policy or shared-simulator result is malformed."""


class DeterministicBaseline(Protocol):
    baseline_id: str

    def choose(self, observation: TradingObservation) -> PolicyChoice: ...


@dataclass(frozen=True, slots=True)
class NoTradeBaseline:
    baseline_id: str = "NO_TRADE_V1"

    def choose(self, observation: TradingObservation) -> PolicyChoice:
        if not isinstance(observation, TradingObservation):
            raise BaselineError("baseline requires a typed point-in-time observation")
        return PolicyChoice(PolicyAction.ABSTAIN, (PolicyAction.ABSTAIN,), "FIXED_NO_TRADE_BASELINE")


@dataclass(frozen=True, slots=True)
class FixedThresholdBaseline:
    baseline_id: str
    feature_name: str
    threshold: float
    instrument_id: str
    quantity: Decimal
    action: PolicyAction = PolicyAction.ENTER_LONG
    comparator: str = "GE"

    def __post_init__(self) -> None:
        if not all(value.strip() for value in (self.baseline_id, self.feature_name, self.instrument_id)):
            raise BaselineError("fixed-rule baseline identity and feature are required")
        if isinstance(self.threshold, bool) or not math.isfinite(self.threshold):
            raise BaselineError("baseline threshold must be finite")
        if self.comparator not in {"GE", "LE"}:
            raise BaselineError("fixed-rule comparator must be GE or LE")
        if self.action not in {PolicyAction.ENTER_LONG, PolicyAction.ENTER_SHORT}:
            raise BaselineError("fixed-rule entry baseline must choose a typed long or short action")
        if not isinstance(self.quantity, Decimal) or not self.quantity.is_finite() or self.quantity <= 0:
            raise BaselineError("fixed-rule quantity must be a positive Decimal")

    def choose(self, observation: TradingObservation) -> PolicyChoice:
        if not isinstance(observation, TradingObservation):
            raise BaselineError("baseline requires a typed point-in-time observation")
        raw = observation.market_features.get(self.feature_name)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
            return PolicyChoice(PolicyAction.ABSTAIN, (PolicyAction.ABSTAIN,),
                                "FIXED_RULE_FEATURE_UNAVAILABLE")
        matched = raw >= self.threshold if self.comparator == "GE" else raw <= self.threshold
        if not matched:
            return PolicyChoice(PolicyAction.ABSTAIN, (PolicyAction.ABSTAIN,),
                                "FIXED_RULE_NOT_TRIGGERED")
        return PolicyChoice(self.action, (PolicyAction.ABSTAIN, self.action),
                            "FIXED_THRESHOLD_TRIGGERED", self.instrument_id, self.quantity)


@dataclass(frozen=True, slots=True)
class BroadMarketBuyHoldBaseline:
    """Enter a declared broad-market proxy once and hold it through the shared episode."""

    instrument_id: str
    quantity: Decimal
    baseline_id: str = "BROAD_MARKET_BUY_HOLD_V1"

    def __post_init__(self) -> None:
        if not self.instrument_id.strip() or not self.baseline_id.strip():
            raise BaselineError("broad-market instrument and baseline IDs are required")
        if not isinstance(self.quantity, Decimal) or not self.quantity.is_finite() or self.quantity <= 0:
            raise BaselineError("broad-market quantity must be positive Decimal")

    def choose(self, observation: TradingObservation) -> PolicyChoice:
        if not isinstance(observation, TradingObservation):
            raise BaselineError("baseline requires a typed point-in-time observation")
        if Decimal(str(observation.holdings.get(self.instrument_id, Decimal(0)))) > 0:
            return PolicyChoice(PolicyAction.HOLD, (PolicyAction.ABSTAIN, PolicyAction.HOLD),
                                "BROAD_MARKET_BUY_AND_HOLD")
        return PolicyChoice(PolicyAction.ENTER_LONG, (PolicyAction.ABSTAIN, PolicyAction.ENTER_LONG),
                            "BROAD_MARKET_INITIAL_ENTRY", self.instrument_id, self.quantity)


@dataclass(frozen=True, slots=True)
class MomentumEntryBaseline:
    """Long-only matched momentum entry with an explicit feature and fixed quantity."""

    instrument_id: str
    momentum_feature: str
    minimum_momentum: float
    quantity: Decimal
    baseline_id: str = "MATCHED_MOMENTUM_V1"

    def __post_init__(self) -> None:
        if not all(value.strip() for value in (self.instrument_id, self.momentum_feature, self.baseline_id)):
            raise BaselineError("momentum baseline identities are required")
        if isinstance(self.minimum_momentum, bool) or not math.isfinite(self.minimum_momentum):
            raise BaselineError("momentum threshold must be finite")
        if not isinstance(self.quantity, Decimal) or not self.quantity.is_finite() or self.quantity <= 0:
            raise BaselineError("momentum quantity must be positive Decimal")

    def choose(self, observation: TradingObservation) -> PolicyChoice:
        if not isinstance(observation, TradingObservation):
            raise BaselineError("baseline requires a typed point-in-time observation")
        held = Decimal(str(observation.holdings.get(self.instrument_id, Decimal(0))))
        if held > 0:
            return PolicyChoice(PolicyAction.HOLD, (PolicyAction.ABSTAIN, PolicyAction.HOLD),
                                "MOMENTUM_POSITION_HELD")
        value = observation.market_features.get(self.momentum_feature)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return PolicyChoice(PolicyAction.ABSTAIN, (PolicyAction.ABSTAIN,),
                                "MOMENTUM_FEATURE_UNAVAILABLE")
        if value < self.minimum_momentum:
            return PolicyChoice(PolicyAction.ABSTAIN, (PolicyAction.ABSTAIN,),
                                "MOMENTUM_THRESHOLD_NOT_MET")
        return PolicyChoice(PolicyAction.ENTER_LONG, (PolicyAction.ABSTAIN, PolicyAction.ENTER_LONG),
                            "MOMENTUM_THRESHOLD_MET", self.instrument_id, self.quantity)


@dataclass(frozen=True, slots=True)
class VolatilityScaledBuyHoldBaseline:
    """Long-only buy-and-hold with quantity scaled to a frozen target volatility budget."""

    instrument_id: str
    price_feature: str
    volatility_feature: str
    notional_inr: Decimal
    target_volatility: float
    baseline_id: str = "VOLATILITY_SCALED_BUY_HOLD_V1"

    def __post_init__(self) -> None:
        if not all(value.strip() for value in (self.instrument_id, self.price_feature,
                                               self.volatility_feature, self.baseline_id)):
            raise BaselineError("volatility-scaled baseline identities are required")
        if (not isinstance(self.notional_inr, Decimal) or not self.notional_inr.is_finite()
                or self.notional_inr <= 0 or isinstance(self.target_volatility, bool)
                or not math.isfinite(self.target_volatility) or self.target_volatility <= 0):
            raise BaselineError("notional and target volatility must be finite and positive")

    def choose(self, observation: TradingObservation) -> PolicyChoice:
        if not isinstance(observation, TradingObservation):
            raise BaselineError("baseline requires a typed point-in-time observation")
        if Decimal(str(observation.holdings.get(self.instrument_id, Decimal(0)))) > 0:
            return PolicyChoice(PolicyAction.HOLD, (PolicyAction.ABSTAIN, PolicyAction.HOLD),
                                "VOLATILITY_SCALED_POSITION_HELD")
        price = observation.market_features.get(self.price_feature)
        volatility = observation.market_features.get(self.volatility_feature)
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) or value <= 0 for value in (price, volatility)):
            return PolicyChoice(PolicyAction.ABSTAIN, (PolicyAction.ABSTAIN,),
                                "VOLATILITY_OR_PRICE_UNAVAILABLE")
        assert isinstance(price, (int, float)) and isinstance(volatility, (int, float))
        quantity = (self.notional_inr * Decimal(str(self.target_volatility))
                    / (Decimal(str(price)) * Decimal(str(volatility)))).to_integral_value()
        if quantity <= 0:
            return PolicyChoice(PolicyAction.ABSTAIN, (PolicyAction.ABSTAIN,),
                                "VOLATILITY_SCALED_QUANTITY_BELOW_ONE")
        return PolicyChoice(PolicyAction.ENTER_LONG, (PolicyAction.ABSTAIN, PolicyAction.ENTER_LONG),
                            "VOLATILITY_SCALED_INITIAL_ENTRY", self.instrument_id, quantity)


@dataclass(frozen=True, slots=True)
class ThresholdedForecastBaseline:
    """Long-only threshold policy whose entry is still subject to full paper admissibility."""

    probability_feature: str
    instrument_id: str
    probability_threshold: float
    quantity: Decimal
    baseline_id: str = "THRESHOLDED_FORECAST_RISK_GATED_V1"

    def __post_init__(self) -> None:
        if not all(value.strip() for value in (self.probability_feature, self.instrument_id, self.baseline_id)):
            raise BaselineError("forecast threshold baseline identities are required")
        if (isinstance(self.probability_threshold, bool) or not math.isfinite(self.probability_threshold)
                or not 0 < self.probability_threshold <= 1):
            raise BaselineError("probability threshold must be in (0, 1]")
        if not isinstance(self.quantity, Decimal) or not self.quantity.is_finite() or self.quantity <= 0:
            raise BaselineError("forecast threshold quantity must be positive Decimal")

    def choose(self, observation: TradingObservation) -> PolicyChoice:
        if not isinstance(observation, TradingObservation):
            raise BaselineError("baseline requires a typed point-in-time observation")
        if observation.data_health.value != "HEALTHY" or observation.outstanding_orders \
                or observation.remaining_time_seconds <= 0:
            return PolicyChoice(PolicyAction.ABSTAIN, (PolicyAction.ABSTAIN,),
                                "FORECAST_BASELINE_UNHEALTHY_OR_INELIGIBLE")
        held = Decimal(str(observation.holdings.get(self.instrument_id, Decimal(0))))
        if held > 0:
            return PolicyChoice(PolicyAction.HOLD, (PolicyAction.ABSTAIN, PolicyAction.HOLD),
                                "FORECAST_BASELINE_HOLD")
        probability = observation.market_features.get(self.probability_feature)
        if (isinstance(probability, bool) or not isinstance(probability, (int, float))
                or not math.isfinite(probability) or not 0 <= probability <= 1):
            return PolicyChoice(PolicyAction.ABSTAIN, (PolicyAction.ABSTAIN,),
                                "FORECAST_PROBABILITY_UNAVAILABLE")
        if probability < self.probability_threshold:
            return PolicyChoice(PolicyAction.ABSTAIN, (PolicyAction.ABSTAIN,),
                                "FORECAST_BELOW_ENTRY_THRESHOLD")
        return PolicyChoice(PolicyAction.ENTER_LONG, (PolicyAction.ABSTAIN, PolicyAction.ENTER_LONG),
                            "FORECAST_THRESHOLD_MET", self.instrument_id, self.quantity)


@dataclass(frozen=True, slots=True)
class BuyHoldSellStopBaseline:
    """Deterministic long-only threshold policy with fixed stop, target, and time exit."""

    baseline_id: str
    instrument_id: str
    signal_feature: str
    current_price_feature: str
    entry_price_feature: str
    held_bars_feature: str
    buy_threshold: float
    sell_threshold: float
    quantity: Decimal
    position_id: str
    stop_loss_fraction: float
    take_profit_fraction: float
    maximum_holding_bars: int

    def __post_init__(self) -> None:
        if not all(value.strip() for value in (self.baseline_id, self.instrument_id,
                                               self.signal_feature, self.current_price_feature,
                                               self.entry_price_feature, self.held_bars_feature,
                                               self.position_id)):
            raise BaselineError("buy/hold/sell policy IDs and feature names are required")
        for name in ("buy_threshold", "sell_threshold"):
            value = getattr(self, name)
            if isinstance(value, bool) or not math.isfinite(value):
                raise BaselineError(f"{name} must be finite")
        if self.buy_threshold <= self.sell_threshold:
            raise BaselineError("buy threshold must be greater than sell threshold")
        for name in ("stop_loss_fraction", "take_profit_fraction"):
            value = getattr(self, name)
            if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise BaselineError(f"{name} must be finite and positive")
        if self.stop_loss_fraction >= 1:
            raise BaselineError("stop-loss fraction must be less than one")
        if not isinstance(self.quantity, Decimal) or not self.quantity.is_finite() or self.quantity <= 0:
            raise BaselineError("fixed policy quantity must be positive Decimal")
        if type(self.maximum_holding_bars) is not int or self.maximum_holding_bars < 1:
            raise BaselineError("maximum_holding_bars must be a positive integer")

    def choose(self, observation: TradingObservation) -> PolicyChoice:
        if not isinstance(observation, TradingObservation):
            raise BaselineError("baseline requires a typed point-in-time observation")
        holding = Decimal(str(observation.holdings.get(self.instrument_id, Decimal(0))))
        raw_signal = observation.market_features.get(self.signal_feature)
        if isinstance(raw_signal, bool) or not isinstance(raw_signal, (int, float)) \
                or not math.isfinite(raw_signal):
            return PolicyChoice(PolicyAction.ABSTAIN if holding == 0 else PolicyAction.HOLD,
                                (PolicyAction.ABSTAIN,) if holding == 0 else
                                (PolicyAction.ABSTAIN, PolicyAction.HOLD),
                                "BUY_HOLD_SELL_SIGNAL_UNAVAILABLE")
        if holding < 0:
            return PolicyChoice(PolicyAction.HOLD, (PolicyAction.ABSTAIN, PolicyAction.HOLD),
                                "SHORT_POSITION_OUTSIDE_LONG_ONLY_BASELINE")
        if holding == 0:
            if raw_signal >= self.buy_threshold:
                return PolicyChoice(PolicyAction.ENTER_LONG,
                                    (PolicyAction.ABSTAIN, PolicyAction.ENTER_LONG),
                                    "BUY_THRESHOLD_MET", self.instrument_id, self.quantity)
            return PolicyChoice(PolicyAction.ABSTAIN, (PolicyAction.ABSTAIN,), "CASH_BELOW_BUY_THRESHOLD")
        price = observation.market_features.get(self.current_price_feature)
        entry_price = observation.market_features.get(self.entry_price_feature)
        held_bars = observation.market_features.get(self.held_bars_feature)
        if (isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price)
                or price <= 0 or isinstance(entry_price, bool)
                or not isinstance(entry_price, (int, float)) or not math.isfinite(entry_price)
                or entry_price <= 0 or type(held_bars) is not int or held_bars < 0):
            return PolicyChoice(PolicyAction.HOLD, (PolicyAction.ABSTAIN, PolicyAction.HOLD),
                                "EXIT_DATA_UNAVAILABLE_HOLD")
        reason = None
        current_decimal, entry_decimal = Decimal(str(price)), Decimal(str(entry_price))
        stop_price = entry_decimal * (Decimal(1) - Decimal(str(self.stop_loss_fraction)))
        target_price = entry_decimal * (Decimal(1) + Decimal(str(self.take_profit_fraction)))
        if current_decimal <= stop_price:
            reason = "FIXED_STOP_LOSS"
        elif current_decimal >= target_price:
            reason = "FIXED_TAKE_PROFIT"
        elif held_bars >= self.maximum_holding_bars:
            reason = "FIXED_TIME_STOP"
        elif raw_signal <= self.sell_threshold:
            reason = "SELL_THRESHOLD_MET"
        if reason is None:
            return PolicyChoice(PolicyAction.HOLD, (PolicyAction.ABSTAIN, PolicyAction.HOLD),
                                "SIGNAL_WITHIN_HOLD_BAND")
        return PolicyChoice(PolicyAction.CLOSE_POSITION,
                            (PolicyAction.ABSTAIN, PolicyAction.CLOSE_POSITION), reason,
                            self.instrument_id, abs(holding), self.position_id)


@dataclass(frozen=True, slots=True)
class BaselineEpisodeResult:
    baseline_id: str
    simulator_id: str
    transitions: tuple[RealizedTransition, ...]
    net_reward_inr: Decimal
    terminal: bool
    result_sha256: str


def run_baseline_episode(
    *, policy: DeterministicBaseline, simulator_id: str,
    initial_observation: TradingObservation,
    stepper: Callable[[TradingObservation, PolicyChoice], tuple[RealizedTransition, bool]],
    maximum_steps: int,
) -> BaselineEpisodeResult:
    """Run one deterministic baseline using the exact same caller-supplied simulator stepper."""
    if (not isinstance(simulator_id, str) or not simulator_id.strip()
            or not callable(stepper) or type(maximum_steps) is not int or maximum_steps < 1):
        raise BaselineError("simulator identity, stepper and positive maximum_steps are required")
    observation = initial_observation
    rows: list[RealizedTransition] = []
    terminal = False
    for _ in range(maximum_steps):
        choice = policy.choose(observation)
        transition, terminal = stepper(observation, choice)
        if (not isinstance(transition, RealizedTransition)
                or transition.decision_observation.state_sha256 != observation.state_sha256
                or transition.choice != choice):
            raise BaselineError("shared simulator returned a transition for another state or action")
        rows.append(transition)
        observation = transition.next_observation
        if terminal:
            break
    total = sum((row.net_reward_inr for row in rows), Decimal(0))
    body = {"baseline_id": policy.baseline_id, "simulator_id": simulator_id,
            "transition_sha256": [row.machine_record()["transition_sha256"] for row in rows],
            "net_reward_inr": str(total), "terminal": terminal,
            "profitability_claim": False}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()
    return BaselineEpisodeResult(policy.baseline_id, simulator_id, tuple(rows), total, terminal, digest)


def run_admissible_threshold_episode(
    *, policy: ThresholdedForecastBaseline, simulator_id: str,
    initial_observation: TradingObservation,
    stepper: Callable[[TradingObservation, PolicyChoice], tuple[RealizedTransition, bool]],
    admissibility_gate: Callable[[TradingObservation, PolicyChoice], TradeDecision],
    maximum_steps: int,
) -> BaselineEpisodeResult:
    """Run the forecast policy only after the complete paper trade-admissibility gate passes.

    `admissibility_gate` should call `evaluate_trade_admissibility` with the frozen cohort,
    quote, cost, approval, budget, volatility, portfolio utility, confidence, and strategy-freeze
    evidence. Any absent, non-TRADE, reason-bearing, receiptless, or broker-authorized decision
    becomes cash/abstain. Realized transitions still come exclusively from the shared paper stepper.
    """
    if (not isinstance(policy, ThresholdedForecastBaseline) or not simulator_id.strip()
            or not callable(stepper) or not callable(admissibility_gate)
            or type(maximum_steps) is not int or maximum_steps < 1):
        raise BaselineError("threshold policy, simulator, gates, and positive maximum_steps are required")
    observation = initial_observation
    transitions: list[RealizedTransition] = []
    gate_receipts: list[dict[str, str]] = []
    terminal = False
    for _ in range(maximum_steps):
        choice = policy.choose(observation)
        if choice.action is PolicyAction.ENTER_LONG:
            decision = admissibility_gate(observation, choice)
            if not isinstance(decision, TradeDecision):
                raise BaselineError("forecast entry requires a typed TradeDecision from the admissibility gate")
            admitted = (decision.state is DecisionState.TRADE and not decision.reasons
                        and decision.cohort_sha256 is not None
                        and decision.economic_receipt_sha256 is not None
                        and decision.expected_net_pnl_inr is not None
                        and decision.expected_net_pnl_inr > 0 and not decision.is_broker_authorization)
            if admitted:
                gate_receipts.append({"cohort_sha256": decision.cohort_sha256 or "",
                                      "economic_receipt_sha256": decision.economic_receipt_sha256 or ""})
            else:
                reason = decision.reasons[0].value if decision.reasons else decision.state.value
                choice = PolicyChoice(PolicyAction.ABSTAIN, (PolicyAction.ABSTAIN,),
                                      f"RISK_GATE_DENIED_{reason}")
        transition, terminal = stepper(observation, choice)
        if (not isinstance(transition, RealizedTransition)
                or transition.decision_observation.state_sha256 != observation.state_sha256
                or transition.choice != choice):
            raise BaselineError("shared simulator returned a transition for another state or action")
        transitions.append(transition)
        observation = transition.next_observation
        if terminal:
            break
    total = sum((row.net_reward_inr for row in transitions), Decimal(0))
    body = {"baseline_id": policy.baseline_id, "simulator_id": simulator_id,
            "transition_sha256": [row.machine_record()["transition_sha256"] for row in transitions],
            "admissibility_receipts": gate_receipts, "net_reward_inr": str(total),
            "terminal": terminal, "profitability_claim": False, "broker_authorization": False}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()
    return BaselineEpisodeResult(policy.baseline_id, simulator_id, tuple(transitions), total, terminal, digest)


__all__ = ["BaselineEpisodeResult", "BaselineError", "BroadMarketBuyHoldBaseline",
           "DeterministicBaseline", "FixedThresholdBaseline", "MomentumEntryBaseline",
           "BuyHoldSellStopBaseline", "NoTradeBaseline", "ThresholdedForecastBaseline",
           "VolatilityScaledBuyHoldBaseline",
           "run_admissible_threshold_episode", "run_baseline_episode"]
