"""Point-in-time partially observed trading transitions for research and paper learning.

This contract contains observations and realized transitions only. It never exposes a
future price path to a policy and grants no execution or promotion authority.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from types import MappingProxyType
from enum import StrEnum
from typing import Any, Mapping

from financial_brain.agents.contracts import EvidenceRef
from financial_brain.kernel.trade_admissibility import DecisionState, TradeDecision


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
class ProjectedPolicyAction:
    """The risk governor's feasible paper action; never a broker instruction."""

    action: PolicyAction
    instrument_id: str | None
    quantity: Decimal | None
    requested_quantity: Decimal | None
    reason_codes: tuple[str, ...]
    risk_decision_sha256: str
    evidence_sha256: str
    paper_intent_only: bool = True
    physical_execution_authorized: bool = False


@dataclass(frozen=True, slots=True)
class StepExecutionConstraints:
    """Frozen, evidence-linked execution limits for one learner decision step.

    This is a research/paper constraint contract, not a substitute for a broker's
    current instrument master. Missing settlement or market-rule coverage is rejected.
    """

    instrument_id: str
    observed_at_utc: datetime
    session_date: date
    asset_class: str
    instrument_eligible: bool
    eligibility_reasons: tuple[str, ...]
    trading_phase: str
    lot_size: Decimal
    maximum_order_quantity: Decimal
    reference_price_inr: Decimal
    lower_price_limit_inr: Decimal | None
    upper_price_limit_inr: Decimal | None
    expiry: date | None
    short_allowed: bool
    available_cash_inr: Decimal
    cash_debit_per_unit_inr: Decimal
    available_margin_inr: Decimal
    margin_per_unit_inr: Decimal
    settlement_debit_per_unit_inr: Mapping[str, Decimal]
    available_cash_by_settlement_date_inr: Mapping[str, Decimal]
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self) -> None:
        if not self.instrument_id.strip() or not isinstance(self.session_date, date):
            raise POMDPError("constraint snapshot needs an instrument and session date")
        observed = _aware(self.observed_at_utc, "constraint observation time")
        object.__setattr__(self, "observed_at_utc", observed)
        if self.asset_class not in {"EQUITY", "ETF", "OPTION", "FUTURE"}:
            raise POMDPError("unsupported or missing constraint asset class")
        if type(self.instrument_eligible) is not bool or type(self.short_allowed) is not bool:
            raise POMDPError("eligibility and short permission must be explicit booleans")
        if self.instrument_eligible and self.eligibility_reasons:
            raise POMDPError("eligible instrument cannot have blocking eligibility reasons")
        if not self.instrument_eligible and not self.eligibility_reasons:
            raise POMDPError("ineligible instrument requires explicit blocking reasons")
        if self.trading_phase != "CONTINUOUS":
            raise POMDPError("learner orders require an explicitly continuous trading phase")
        if self.asset_class in {"OPTION", "FUTURE"} and (
                self.expiry is None or self.expiry <= self.session_date):
            raise POMDPError("derivative contract is missing or expired for this session")
        if self.asset_class in {"EQUITY", "ETF"} and self.expiry is not None:
            raise POMDPError("cash instrument cannot carry derivative expiry")
        for name in ("lot_size", "maximum_order_quantity", "reference_price_inr",
                     "available_cash_inr", "cash_debit_per_unit_inr", "available_margin_inr",
                     "margin_per_unit_inr"):
            value = _decimal(getattr(self, name), name)
            if value < 0 or (name in {"lot_size", "maximum_order_quantity", "reference_price_inr"}
                             and value <= 0):
                raise POMDPError(f"{name} must be nonnegative and positive where required")
            if name in {"lot_size", "maximum_order_quantity"} and value != value.to_integral_value():
                raise POMDPError(f"{name} must use whole share/contract units")
            object.__setattr__(self, name, value)
        for name in ("lower_price_limit_inr", "upper_price_limit_inr"):
            raw = getattr(self, name)
            if raw is not None:
                value = _decimal(raw, name)
                if value <= 0:
                    raise POMDPError(f"{name} must be positive")
                object.__setattr__(self, name, value)
        if (self.lower_price_limit_inr is not None and
                self.reference_price_inr <= self.lower_price_limit_inr) or (
                self.upper_price_limit_inr is not None and
                self.reference_price_inr >= self.upper_price_limit_inr):
            raise POMDPError("reference price is at or outside the exchange price limits")
        if (not isinstance(self.settlement_debit_per_unit_inr, Mapping)
                or not self.settlement_debit_per_unit_inr
                or not isinstance(self.available_cash_by_settlement_date_inr, Mapping)
                or set(self.settlement_debit_per_unit_inr) != set(self.available_cash_by_settlement_date_inr)):
            raise POMDPError("settlement cash debits and available cash must cover identical dates")
        debits: dict[str, Decimal] = {}
        cash: dict[str, Decimal] = {}
        for day, raw in self.settlement_debit_per_unit_inr.items():
            try:
                parsed_day = date.fromisoformat(day)
            except (TypeError, ValueError) as exc:
                raise POMDPError("settlement dates must be ISO calendar dates") from exc
            if parsed_day.isoformat() != day or parsed_day < self.session_date:
                raise POMDPError("settlement date is noncanonical or precedes the session")
            debit = _decimal(raw, f"settlement debit {day}")
            balance = _decimal(self.available_cash_by_settlement_date_inr[day], f"settlement cash {day}")
            if debit < 0 or balance < 0:
                raise POMDPError("settlement debits and available cash cannot be negative")
            debits[day], cash[day] = debit, balance
        if not isinstance(self.evidence, tuple) or not self.evidence or any(
                not isinstance(ref, EvidenceRef) or ref.available_at_utc > observed for ref in self.evidence):
            raise POMDPError("constraint snapshot requires decision-time evidence")
        object.__setattr__(self, "settlement_debit_per_unit_inr", MappingProxyType(debits))
        object.__setattr__(self, "available_cash_by_settlement_date_inr", MappingProxyType(cash))

    def maximum_feasible_quantity(self, decision_time: datetime, *, closing: bool = False) -> Decimal:
        """Compute whole-lot capacity under exchange, cash, margin and dated settlement caps."""
        cutoff = _aware(decision_time, "decision time")
        if self.observed_at_utc > cutoff or any(ref.available_at_utc > cutoff for ref in self.evidence):
            raise POMDPError("execution constraints were not available at the policy decision")
        capacity = self.maximum_order_quantity
        if not closing:
            if self.cash_debit_per_unit_inr > 0:
                capacity = min(capacity, self.available_cash_inr / self.cash_debit_per_unit_inr)
            if self.margin_per_unit_inr > 0:
                capacity = min(capacity, self.available_margin_inr / self.margin_per_unit_inr)
        cumulative_settlement_debit = Decimal(0)
        for day in sorted(self.settlement_debit_per_unit_inr):
            debit = self.settlement_debit_per_unit_inr[day]
            if debit > 0:
                cumulative_settlement_debit += debit
                capacity = min(capacity, self.available_cash_by_settlement_date_inr[day]
                               / cumulative_settlement_debit)
        lots = (capacity / self.lot_size).to_integral_value(rounding=ROUND_FLOOR)
        return lots * self.lot_size


def project_policy_action_with_constraints(
    choice: PolicyChoice, observation: TradingObservation, *, risk_decision: TradeDecision,
    constraints: StepExecutionConstraints, gate_evidence: EvidenceRef,
) -> ProjectedPolicyAction:
    """Project each policy action through frozen, point-in-time execution constraints."""
    choice.validate_for(observation)
    if choice.action in {PolicyAction.HOLD, PolicyAction.ABSTAIN}:
        return project_policy_action(
            choice, observation, risk_decision=risk_decision,
            instrument_eligible=True, reference_price_inr=Decimal(1),
            max_feasible_quantity=Decimal(0), lot_size=Decimal(1), gate_evidence=gate_evidence)
    assert choice.instrument_id is not None and choice.quantity is not None
    if choice.instrument_id != constraints.instrument_id:
        raise POMDPError("constraint snapshot instrument does not match policy action")
    quantity = constraints.maximum_feasible_quantity(
        observation.observed_at_utc, closing=choice.action is PolicyAction.CLOSE_POSITION)
    if choice.action is PolicyAction.ENTER_SHORT and not constraints.short_allowed:
        quantity = Decimal(0)
    projected = project_policy_action(
        choice, observation, risk_decision=risk_decision,
        instrument_eligible=constraints.instrument_eligible,
        reference_price_inr=constraints.reference_price_inr,
        max_feasible_quantity=quantity, lot_size=constraints.lot_size,
        gate_evidence=gate_evidence)
    if not constraints.instrument_eligible and projected.action is PolicyAction.ABSTAIN:
        return ProjectedPolicyAction(
            projected.action, None, None, projected.requested_quantity,
            constraints.eligibility_reasons, projected.risk_decision_sha256,
            _digest([ref.sha256 for ref in constraints.evidence]))
    return projected


def project_policy_action(choice: PolicyChoice, observation: TradingObservation, *,
                          risk_decision: TradeDecision, instrument_eligible: bool,
                          reference_price_inr: Decimal | str | int | float,
                          max_feasible_quantity: Decimal | str | int | float,
                          lot_size: Decimal | str | int | float,
                          gate_evidence: EvidenceRef) -> ProjectedPolicyAction:
    """Project a policy request through existing admissibility and sizing facts.

    ``max_feasible_quantity`` must already account for cash/margin, venue limits,
    contract eligibility, and the account's frozen risk budget. All source evidence
    must be known at the policy observation time.
    """
    choice.validate_for(observation)
    if not isinstance(risk_decision, TradeDecision):
        raise POMDPError("action projection requires the canonical trade-admissibility verdict")
    if type(instrument_eligible) is not bool:
        raise POMDPError("instrument_eligible must be an explicit boolean")
    if not isinstance(gate_evidence, EvidenceRef) or gate_evidence.available_at_utc > observation.observed_at_utc:
        raise POMDPError("risk projection evidence must be available by the decision observation")
    risk_payload = {
        "state": risk_decision.state.value,
        "reasons": [reason.value for reason in risk_decision.reasons],
        "cohort_sha256": risk_decision.cohort_sha256,
        "expected_net_pnl_inr": (str(risk_decision.expected_net_pnl_inr)
                                  if risk_decision.expected_net_pnl_inr is not None else None),
        "economic_receipt_sha256": risk_decision.economic_receipt_sha256,
        "is_broker_authorization": risk_decision.is_broker_authorization,
    }
    risk_hash = _digest(risk_payload)
    if choice.action in {PolicyAction.HOLD, PolicyAction.ABSTAIN}:
        return ProjectedPolicyAction(choice.action, None, None, None, (choice.reason_code,), **{
            "risk_decision_sha256": risk_hash, "evidence_sha256": gate_evidence.sha256})

    assert choice.instrument_id is not None and choice.quantity is not None
    requested = _decimal(choice.quantity, "requested action quantity")
    if observation.data_health is not DataHealth.HEALTHY:
        return ProjectedPolicyAction(PolicyAction.ABSTAIN, None, None, requested,
                                     ("MARKET_DATA_NOT_HEALTHY",), risk_hash, gate_evidence.sha256)
    if not instrument_eligible:
        return ProjectedPolicyAction(PolicyAction.ABSTAIN, None, None, requested,
                                     ("INSTRUMENT_NOT_ELIGIBLE",), risk_hash, gate_evidence.sha256)

    if choice.action is PolicyAction.CLOSE_POSITION:
        held = abs(_decimal(observation.holdings.get(choice.instrument_id, Decimal(0)), "observed holding"))
        quantity = min(requested, held)
        if quantity <= 0:
            return ProjectedPolicyAction(PolicyAction.ABSTAIN, None, None, requested,
                                         ("NO_OPEN_POSITION",), risk_hash, gate_evidence.sha256)
        return ProjectedPolicyAction(PolicyAction.CLOSE_POSITION, choice.instrument_id, quantity,
                                     requested, (choice.reason_code,), risk_hash, gate_evidence.sha256)

    if risk_decision.state is not DecisionState.TRADE:
        reasons = tuple(reason.value for reason in risk_decision.reasons) or ("RISK_GOVERNOR_DENIED",)
        return ProjectedPolicyAction(PolicyAction.ABSTAIN, None, None, requested, reasons,
                                     risk_hash, gate_evidence.sha256)
    price = _decimal(reference_price_inr, "reference_price_inr")
    capacity = _decimal(max_feasible_quantity, "max_feasible_quantity")
    lot = _decimal(lot_size, "lot_size")
    if price <= 0 or capacity < 0 or lot <= 0:
        raise POMDPError("reference price and lot size must be positive; capacity cannot be negative")
    requested_lots = (requested / lot).to_integral_value(rounding=ROUND_FLOOR)
    feasible_lots = (capacity / lot).to_integral_value(rounding=ROUND_FLOOR)
    quantity = min(requested_lots, feasible_lots) * lot
    if quantity <= 0:
        return ProjectedPolicyAction(PolicyAction.ABSTAIN, None, None, requested,
                                     ("NO_FEASIBLE_WHOLE_LOT",), risk_hash, gate_evidence.sha256)
    reasons = (("SIZE_PROJECTED_BY_RISK_GOVERNOR",) if quantity < requested else (choice.reason_code,))
    return ProjectedPolicyAction(choice.action, choice.instrument_id, quantity, requested,
                                 reasons, risk_hash, gate_evidence.sha256)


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


__all__ = ["DataHealth", "PolicyAction", "PolicyChoice", "POMDPError", "ProjectedPolicyAction",
           "RealizedTransition", "StepExecutionConstraints", "TradingObservation",
           "project_policy_action", "project_policy_action_with_constraints"]
