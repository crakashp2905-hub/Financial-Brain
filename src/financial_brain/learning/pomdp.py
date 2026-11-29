"""Point-in-time partially observed trading transitions for research and paper learning.

This contract contains observations and realized transitions only. It never exposes a
future price path to a policy and grants no execution or promotion authority.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from enum import StrEnum
from typing import Any, Mapping

from financial_brain.agents.contracts import EvidenceRef


class POMDPError(ValueError):
    """Observation, action, transition or realized reward violates causal constraints."""


class DataHealth(StrEnum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    UNUSABLE = "UNUSABLE"


class PolicyAction(StrEnum):
    ENTER_LONG = "ENTER_LONG"
    ENTER_SHORT = "ENTER_SHORT"
    CLOSE_POSITION = "CLOSE_POSITION"
    HOLD = "HOLD"
    ABSTAIN = "ABSTAIN"


def _aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise POMDPError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _decimal(value: Decimal | str | int | float, field: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise POMDPError(f"{field} must be decimal") from exc
    if not result.is_finite():
        raise POMDPError(f"{field} must be finite")
    return result


def _canonical(value: Any) -> Any:
    if isinstance(value, datetime):
        return _aware(value, "state timestamp").isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _canonical(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (tuple, list)):
        return [_canonical(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        raise POMDPError("state values must be finite")
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise POMDPError(f"unsupported state value type: {type(value).__name__}")


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze(item) for key, item in value.items()})
    if isinstance(value, (tuple, list)):
        return tuple(_freeze(item) for item in value)
    return value


def _digest(value: object) -> str:
    raw = json.dumps(_canonical(value), sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class TradingObservation:
    """The information available to a policy at one decision time."""

    observation_id: str
    observed_at_utc: datetime
    market_features: Mapping[str, Any]
    holdings: Mapping[str, Decimal | str | int | float]
    cash_inr: Decimal | str | int | float
    drawdown_fraction: float
    outstanding_orders: tuple[str, ...]
    remaining_time_seconds: int
    data_health: DataHealth
    model_uncertainty: Mapping[str, float]
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self) -> None:
        if not self.observation_id.strip():
            raise POMDPError("observation_id is required")
        observed_at = _aware(self.observed_at_utc, "observation time")
        object.__setattr__(self, "observed_at_utc", observed_at)
        if not isinstance(self.data_health, DataHealth):
            raise POMDPError("data_health must use the closed DataHealth enum")
        cash = _decimal(self.cash_inr, "cash_inr")
        object.__setattr__(self, "cash_inr", cash)
        if not math.isfinite(self.drawdown_fraction) or self.drawdown_fraction < 0:
            raise POMDPError("drawdown_fraction must be finite and nonnegative")
        if type(self.remaining_time_seconds) is not int or self.remaining_time_seconds < 0:
            raise POMDPError("remaining_time_seconds must be a nonnegative integer")
        if (not isinstance(self.outstanding_orders, tuple)
                or any(not isinstance(item, str) or not item.strip() for item in self.outstanding_orders)
                or len(set(self.outstanding_orders)) != len(self.outstanding_orders)):
            raise POMDPError("outstanding_orders must contain unique nonempty IDs")
        if (not isinstance(self.evidence, tuple) or not self.evidence
                or any(not isinstance(item, EvidenceRef) for item in self.evidence)):
            raise POMDPError("observations require typed source evidence")
        if any(item.available_at_utc > observed_at for item in self.evidence):
            raise POMDPError("observation cites evidence unavailable at decision time")
        holdings = {str(key): _decimal(value, f"holding {key}") for key, value in self.holdings.items()}
        if any(not key.strip() for key in holdings):
            raise POMDPError("holding instrument IDs must be nonempty")
        object.__setattr__(self, "holdings", MappingProxyType(holdings))
        for name, values in (("market_features", self.market_features),
                             ("model_uncertainty", self.model_uncertainty)):
            if not isinstance(values, Mapping) or not values:
                raise POMDPError(f"{name} must be a nonempty mapping")
            canonical = _canonical(values)
            if name == "model_uncertainty" and any(
                    not isinstance(value, (int, float)) or isinstance(value, bool)
                    or not math.isfinite(value) or value < 0 for value in values.values()):
                raise POMDPError("model uncertainty values must be finite and nonnegative")
            object.__setattr__(self, name, _freeze(canonical))

    def payload(self) -> dict[str, Any]:
        return {
            "observation_id": self.observation_id,
            "observed_at_utc": self.observed_at_utc.isoformat(),
            "market_features": _canonical(self.market_features),
            "holdings": _canonical(self.holdings), "cash_inr": str(self.cash_inr),
            "drawdown_fraction": self.drawdown_fraction,
            "outstanding_orders": list(self.outstanding_orders),
            "remaining_time_seconds": self.remaining_time_seconds,
            "data_health": self.data_health.value,
            "model_uncertainty": _canonical(self.model_uncertainty),
            "evidence": [{"evidence_id": item.evidence_id, "sha256": item.sha256,
                          "available_at_utc": item.available_at_utc.isoformat(),
                          "source_id": item.source_id} for item in self.evidence],
        }

    @property
    def state_sha256(self) -> str:
        return _digest(self.payload())


@dataclass(frozen=True, slots=True)
class PolicyChoice:
    """An action chosen from declared support; abstention is always representable."""

    action: PolicyAction
    eligible_actions: tuple[PolicyAction, ...]
    reason_code: str
    instrument_id: str | None = None
    quantity: Decimal | str | int | float | None = None
    position_id: str | None = None

    def validate_for(self, observation: TradingObservation) -> None:
        if not isinstance(self.action, PolicyAction) or not self.reason_code.strip():
            raise POMDPError("policy choice needs a typed action and reason code")
        if (not self.eligible_actions or any(not isinstance(action, PolicyAction)
                                             for action in self.eligible_actions)
                or len(set(self.eligible_actions)) != len(self.eligible_actions)):
            raise POMDPError("eligible action support must be explicit, typed, and unique")
        if PolicyAction.ABSTAIN not in self.eligible_actions:
            raise POMDPError("ABSTAIN must always remain in policy action support")
        if self.action not in self.eligible_actions:
            raise POMDPError("chosen action is outside eligible policy support")
        order_action = self.action in {PolicyAction.ENTER_LONG, PolicyAction.ENTER_SHORT,
                                       PolicyAction.CLOSE_POSITION}
        if order_action and (not self.instrument_id or not self.instrument_id.strip()
                             or self.quantity is None):
            raise POMDPError("position actions require an instrument and quantity")
        if order_action:
            raw_quantity = self.quantity
            assert raw_quantity is not None
            quantity = _decimal(raw_quantity, "action quantity")
            if quantity <= 0:
                raise POMDPError("action quantity must be positive")
            object.__setattr__(self, "quantity", quantity)
        elif self.instrument_id is not None or self.quantity is not None or self.position_id is not None:
            raise POMDPError("HOLD/ABSTAIN cannot carry executable position fields")
        if self.action is PolicyAction.CLOSE_POSITION:
            if not self.position_id or not self.position_id.strip():
                raise POMDPError("CLOSE_POSITION requires an existing position_id")
            held_value = observation.holdings.get(self.instrument_id or "", Decimal(0))
            held = _decimal(held_value, "observed holding")
            raw_quantity = self.quantity
            assert raw_quantity is not None
            if abs(held) < _decimal(raw_quantity, "action quantity"):
                raise POMDPError("close quantity exceeds the observed open position")
        elif self.position_id is not None:
            raise POMDPError("position_id is only valid for CLOSE_POSITION")


@dataclass(frozen=True, slots=True)
class RealizedTransition:
    """A later observed state and net reward; future data is absent until resolved."""

    decision_observation: TradingObservation
    choice: PolicyChoice
    next_observation: TradingObservation
    reward_available_at_utc: datetime
    gross_reward_inr: Decimal | str | int | float
    realized_cost_inr: Decimal | str | int | float
    reward_evidence: EvidenceRef
    terminal: bool = False

    def __post_init__(self) -> None:
        if (not isinstance(self.decision_observation, TradingObservation)
                or not isinstance(self.choice, PolicyChoice)
                or not isinstance(self.next_observation, TradingObservation)):
            raise POMDPError("transition requires decision/next observations and a policy choice")
        self.choice.validate_for(self.decision_observation)
        if self.next_observation.observed_at_utc <= self.decision_observation.observed_at_utc:
            raise POMDPError("next observation must follow the policy decision in event time")
        available = _aware(self.reward_available_at_utc, "reward availability time")
        object.__setattr__(self, "reward_available_at_utc", available)
        if available < self.next_observation.observed_at_utc:
            raise POMDPError("reward cannot be available before its next observed state")
        if not isinstance(self.reward_evidence, EvidenceRef) or self.reward_evidence.available_at_utc > available:
            raise POMDPError("realized reward needs evidence available by the reward clock")
        gross = _decimal(self.gross_reward_inr, "gross_reward_inr")
        costs = _decimal(self.realized_cost_inr, "realized_cost_inr")
        if costs < 0:
            raise POMDPError("realized costs cannot be negative")
        if self.choice.action in {PolicyAction.ABSTAIN, PolicyAction.HOLD} and (gross != 0 or costs != 0):
            raise POMDPError("non-order actions cannot claim realized trading P&L or costs")
        object.__setattr__(self, "gross_reward_inr", gross)
        object.__setattr__(self, "realized_cost_inr", costs)

    @property
    def net_reward_inr(self) -> Decimal:
        gross = _decimal(self.gross_reward_inr, "gross_reward_inr")
        costs = _decimal(self.realized_cost_inr, "realized_cost_inr")
        return gross - costs

    def machine_record(self) -> dict[str, Any]:
        body = {
            "schema": "fb.pomdp-transition.v1",
            "decision_observation_sha256": self.decision_observation.state_sha256,
            "action": self.choice.action.value,
            "reason_code": self.choice.reason_code,
            "next_observation": self.next_observation.payload(),
            "reward_available_at_utc": self.reward_available_at_utc.isoformat(),
            "gross_reward_inr": str(self.gross_reward_inr),
            "realized_cost_inr": str(self.realized_cost_inr),
            "net_reward_inr": str(self.net_reward_inr),
            "reward_evidence_sha256": self.reward_evidence.sha256,
            "terminal": self.terminal,
            "promotion_authority": False,
        }
        body["transition_sha256"] = _digest(body)
        return body


__all__ = ["DataHealth", "PolicyAction", "PolicyChoice", "POMDPError", "RealizedTransition",
           "TradingObservation"]
