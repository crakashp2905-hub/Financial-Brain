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


__all__ = ["BaselineEpisodeResult", "BaselineError", "DeterministicBaseline",
           "FixedThresholdBaseline", "NoTradeBaseline", "run_baseline_episode"]
