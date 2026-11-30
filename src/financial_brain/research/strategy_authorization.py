"""Paper-only hypothesis/action authorization and per-market capability masks."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from financial_brain.research.strategy_grammar import (
    InstrumentClass,
    OrderAction,
    StrategyGrammar,
)


class PaperAuthorizationError(PermissionError):
    """Candidate scope, hypothesis, evidence or paper mask does not authorize the intent."""


class ExposureHypothesis(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"
    CASH = "CASH"
    HEDGE = "HEDGE"
    LONG_CALL = "LONG_CALL"
    LONG_PUT = "LONG_PUT"


class OptionRight(StrEnum):
    CALL = "CALL"
    PUT = "PUT"


class AuthorizationScope(StrEnum):
    PAPER_RESEARCH_ONLY = "PAPER_RESEARCH_ONLY"


@dataclass(frozen=True, slots=True)
class MarketAuthorization:
    authorization_id: str
    scope: AuthorizationScope
    market: str
    venues: tuple[str, ...]
    instrument_classes: tuple[InstrumentClass, ...]
    instrument_ids: tuple[str, ...]
    allowed_hypotheses: tuple[ExposureHypothesis, ...]
    allowed_actions: tuple[OrderAction, ...]
    authorized_by: str
    source_sha256: str
    effective_from: date
    effective_through: date | None = None

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip() for value in
               (self.authorization_id, self.market, self.authorized_by)):
            raise PaperAuthorizationError("authorization identity, market and author are required")
        if self.scope is not AuthorizationScope.PAPER_RESEARCH_ONLY:
            raise PaperAuthorizationError("this authorization contract permits paper research only")
        for values, label in ((self.venues, "venues"), (self.instrument_classes, "instrument classes"),
                              (self.allowed_hypotheses, "hypotheses"), (self.allowed_actions, "actions")):
            if not isinstance(values, tuple) or not values or len(values) != len(set(values)):
                raise PaperAuthorizationError(f"authorization {label} must be a non-empty unique tuple")
        if not isinstance(self.instrument_ids, tuple) or len(self.instrument_ids) != len(set(self.instrument_ids)):
            raise PaperAuthorizationError("authorization instrument IDs must be a unique tuple")
        if any(not isinstance(value, str) or not value.strip() for value in (*self.venues, *self.instrument_ids)):
            raise PaperAuthorizationError("authorization venue/instrument IDs must be non-empty strings")
        if any(not isinstance(value, InstrumentClass) for value in self.instrument_classes):
            raise PaperAuthorizationError("authorization instrument classes must be typed")
        if any(not isinstance(value, ExposureHypothesis) for value in self.allowed_hypotheses):
            raise PaperAuthorizationError("authorized hypotheses must be typed")
        if any(not isinstance(value, OrderAction) for value in self.allowed_actions):
            raise PaperAuthorizationError("authorized order actions must be typed")
        if type(self.effective_from) is not date or (
            self.effective_through is not None and type(self.effective_through) is not date
        ):
            raise PaperAuthorizationError("authorization effectiveness must use dates")
        if self.effective_through is not None and self.effective_through < self.effective_from:
            raise PaperAuthorizationError("authorization end date precedes start date")
        if not _sha(self.source_sha256):
            raise PaperAuthorizationError("authorization evidence needs a source SHA-256")

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.paper_market_authorization.v1",
            "authorization_id": self.authorization_id,
            "scope": self.scope.value,
            "market": self.market,
            "venues": sorted(self.venues),
            "instrument_classes": sorted(value.value for value in self.instrument_classes),
            "instrument_ids": sorted(self.instrument_ids),
            "allowed_hypotheses": sorted(value.value for value in self.allowed_hypotheses),
            "allowed_actions": sorted(value.value for value in self.allowed_actions),
            "authorized_by": self.authorized_by,
            "source_sha256": self.source_sha256,
            "effective_from": self.effective_from.isoformat(),
            "effective_through": self.effective_through.isoformat() if self.effective_through else None,
        }

    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class PaperActionMask:
    mask_id: str
    market: str
    venues: tuple[str, ...]
    instrument_classes: tuple[InstrumentClass, ...]
    allowed_actions: tuple[OrderAction, ...]
    option_rights: tuple[OptionRight, ...]
    maximum_notional_inr: float
    maximum_units: float

    def __post_init__(self) -> None:
        if not self.mask_id.strip() or not self.market.strip():
            raise PaperAuthorizationError("paper mask ID and market are required")
        for values, label in ((self.venues, "venues"), (self.instrument_classes, "asset classes"),
                              (self.allowed_actions, "actions")):
            if not isinstance(values, tuple) or not values or len(values) != len(set(values)):
                raise PaperAuthorizationError(f"paper mask {label} must be non-empty and unique")
        if any(not isinstance(value, str) or not value.strip() for value in self.venues):
            raise PaperAuthorizationError("paper mask venues must be non-empty strings")
        if any(not isinstance(value, InstrumentClass) for value in self.instrument_classes):
            raise PaperAuthorizationError("paper mask asset classes must be typed")
        if any(not isinstance(value, OrderAction) for value in self.allowed_actions):
            raise PaperAuthorizationError("paper mask actions must be typed")
        if not isinstance(self.option_rights, tuple) or any(not isinstance(value, OptionRight) for value in self.option_rights):
            raise PaperAuthorizationError("option rights must be an immutable typed tuple")
        if InstrumentClass.OPTION in self.instrument_classes and not self.option_rights:
            raise PaperAuthorizationError("option paper masks must explicitly name CALL/PUT rights")
        if InstrumentClass.OPTION not in self.instrument_classes and self.option_rights:
            raise PaperAuthorizationError("option rights cannot be attached to non-option instruments")
        if not _finite_positive(self.maximum_notional_inr) or not _finite_positive(self.maximum_units):
            raise PaperAuthorizationError("paper notional and unit limits must be finite and positive")
        if any(action in (OrderAction.OPEN_LONG_OPTION, OrderAction.CLOSE_LONG_OPTION)
               for action in self.allowed_actions) and InstrumentClass.OPTION not in self.instrument_classes:
            raise PaperAuthorizationError("option actions require OPTION instrument class")
        if any(action in (OrderAction.SELL_SHORT, OrderAction.BUY_TO_COVER)
               for action in self.allowed_actions) and not set(self.instrument_classes).intersection(
                   {InstrumentClass.EQUITY, InstrumentClass.ETF, InstrumentClass.INDEX, InstrumentClass.FUTURE},
               ):
            raise PaperAuthorizationError("short actions require an explicitly supported non-option class")

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.paper_action_mask.v1", "mask_id": self.mask_id, "market": self.market,
            "venues": sorted(self.venues),
            "instrument_classes": sorted(value.value for value in self.instrument_classes),
            "allowed_actions": sorted(value.value for value in self.allowed_actions),
            "option_rights": sorted(value.value for value in self.option_rights),
            "maximum_notional_inr": self.maximum_notional_inr,
            "maximum_units": self.maximum_units,
        }

    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class PaperAuthorizationReceipt:
    grammar_sha256: str
    semantic_trial_sha256: str
    authorization_sha256: str
    action_mask_sha256: str
    hypothesis: ExposureHypothesis
    action: OrderAction
    market: str
    venue: str
    instrument_id: str
    instrument_class: InstrumentClass
    option_right: OptionRight | None
    hedge_reference: str | None
    notional_inr: float
    units: float
    decision_date: date
    receipt_sha256: str


def _sha(value: str) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdef" for char in value)


def _finite_positive(value: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def _finite_nonnegative(value: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def _actions_for_hypothesis(hypothesis: ExposureHypothesis) -> set[OrderAction]:
    return {
        ExposureHypothesis.LONG: {OrderAction.BUY, OrderAction.SELL, OrderAction.NO_TRADE, OrderAction.HOLD},
        ExposureHypothesis.SHORT: {OrderAction.SELL_SHORT, OrderAction.BUY_TO_COVER, OrderAction.NO_TRADE, OrderAction.HOLD},
        ExposureHypothesis.CASH: {OrderAction.NO_TRADE, OrderAction.HOLD},
        ExposureHypothesis.HEDGE: {OrderAction.BUY, OrderAction.SELL, OrderAction.SELL_SHORT,
                                   OrderAction.BUY_TO_COVER, OrderAction.OPEN_LONG_OPTION,
                                   OrderAction.CLOSE_LONG_OPTION, OrderAction.NO_TRADE, OrderAction.HOLD},
        ExposureHypothesis.LONG_CALL: {OrderAction.OPEN_LONG_OPTION, OrderAction.CLOSE_LONG_OPTION,
                                       OrderAction.NO_TRADE, OrderAction.HOLD},
        ExposureHypothesis.LONG_PUT: {OrderAction.OPEN_LONG_OPTION, OrderAction.CLOSE_LONG_OPTION,
                                      OrderAction.NO_TRADE, OrderAction.HOLD},
    }[hypothesis]


def authorize_paper_action(
    grammar: StrategyGrammar,
    authorization: MarketAuthorization,
    action_mask: PaperActionMask,
    *,
    hypothesis: ExposureHypothesis,
    action: OrderAction,
    market: str,
    venue: str,
    instrument_id: str,
    instrument_class: InstrumentClass,
    decision_date: date,
    notional_inr: float,
    units: float,
    option_right: OptionRight | None = None,
    hedge_reference: str | None = None,
) -> PaperAuthorizationReceipt:
    """Authorize a paper proposal only; no live/broker order is created by this function."""
    if not isinstance(grammar, StrategyGrammar) or not isinstance(authorization, MarketAuthorization) or not isinstance(action_mask, PaperActionMask):
        raise PaperAuthorizationError("paper action authorization requires typed grammar, market grant and mask")
    if not isinstance(hypothesis, ExposureHypothesis) or not isinstance(action, OrderAction):
        raise PaperAuthorizationError("hypothesis and action must be allow-listed enums")
    if not isinstance(instrument_class, InstrumentClass):
        raise PaperAuthorizationError("instrument class must be typed")
    if option_right is not None and not isinstance(option_right, OptionRight):
        raise PaperAuthorizationError("option right must be a typed CALL/PUT value")
    if not all(isinstance(value, str) and value.strip() for value in (market, venue, instrument_id)):
        raise PaperAuthorizationError("market, venue and instrument ID are required")
    if type(decision_date) is not date:
        raise PaperAuthorizationError("decision date must be a date")
    no_exposure = action in (OrderAction.NO_TRADE, OrderAction.HOLD)
    if no_exposure:
        if not _finite_nonnegative(notional_inr) or not _finite_nonnegative(units) or notional_inr != 0 or units != 0:
            raise PaperAuthorizationError("no-trade/hold intents must carry zero notional and units")
    elif not _finite_positive(notional_inr) or not _finite_positive(units):
        raise PaperAuthorizationError("paper exposure size must be finite and positive")
    if market != authorization.market or market != action_mask.market:
        raise PaperAuthorizationError("market is outside authorization or paper mask")
    if venue not in authorization.venues or venue not in action_mask.venues:
        raise PaperAuthorizationError("venue is outside authorization or paper mask")
    if venue not in grammar.instrument_scope.venues:
        raise PaperAuthorizationError("venue is outside the strategy instrument scope")
    if instrument_class not in authorization.instrument_classes or instrument_class not in action_mask.instrument_classes:
        raise PaperAuthorizationError("instrument class is outside authorization or paper mask")
    if grammar.instrument_scope.asset_classes and instrument_class not in grammar.instrument_scope.asset_classes:
        raise PaperAuthorizationError("instrument class is outside the strategy instrument scope")
    if grammar.instrument_scope.instrument_ids and instrument_id not in grammar.instrument_scope.instrument_ids:
        raise PaperAuthorizationError("instrument ID is outside the strategy instrument scope")
    if authorization.instrument_ids and instrument_id not in authorization.instrument_ids:
        raise PaperAuthorizationError("instrument ID is outside market authorization scope")
    if decision_date < authorization.effective_from or (
        authorization.effective_through is not None and decision_date > authorization.effective_through
    ):
        raise PaperAuthorizationError("market authorization is not effective at decision date")
    if hypothesis not in authorization.allowed_hypotheses:
        raise PaperAuthorizationError("exposure hypothesis is not authorized")
    if hypothesis in (ExposureHypothesis.LONG_CALL, ExposureHypothesis.LONG_PUT) and instrument_class is not InstrumentClass.OPTION:
        raise PaperAuthorizationError("call/put hypothesis requires an OPTION instrument")
    if action not in grammar.allowed_order_actions or action not in authorization.allowed_actions or action not in action_mask.allowed_actions:
        raise PaperAuthorizationError("action is outside grammar, market authorization or paper-specific mask")
    if action not in _actions_for_hypothesis(hypothesis):
        raise PaperAuthorizationError("action does not match the declared exposure hypothesis")
    required_entry_exit = {grammar.entry.order_action, grammar.exit.order_action}
    if action not in required_entry_exit and action not in (OrderAction.NO_TRADE, OrderAction.HOLD):
        raise PaperAuthorizationError("action is not an entry/exit action in the grammar")
    if hypothesis is ExposureHypothesis.CASH and action not in (OrderAction.NO_TRADE, OrderAction.HOLD):
        raise PaperAuthorizationError("cash hypothesis permits no exposure-changing action")
    if hypothesis is ExposureHypothesis.HEDGE and (not isinstance(hedge_reference, str) or not hedge_reference.strip()):
        raise PaperAuthorizationError("hedge hypothesis requires an explicit hedge reference")
    if hypothesis is not ExposureHypothesis.HEDGE and hedge_reference is not None:
        raise PaperAuthorizationError("hedge reference is only valid for hedge hypotheses")
    if hypothesis in (ExposureHypothesis.LONG_CALL, ExposureHypothesis.LONG_PUT):
        expected_right = OptionRight.CALL if hypothesis is ExposureHypothesis.LONG_CALL else OptionRight.PUT
        if instrument_class is not InstrumentClass.OPTION or option_right is not expected_right:
            raise PaperAuthorizationError("call/put hypothesis must match an OPTION contract right")
        if option_right not in action_mask.option_rights:
            raise PaperAuthorizationError("option right is outside the paper action mask")
    elif instrument_class is InstrumentClass.OPTION:
        if action not in (OrderAction.NO_TRADE, OrderAction.HOLD,
                          OrderAction.CLOSE_LONG_OPTION, OrderAction.OPEN_LONG_OPTION):
            raise PaperAuthorizationError("paper options mask prohibits unsupported option actions")
        if action in (OrderAction.CLOSE_LONG_OPTION, OrderAction.OPEN_LONG_OPTION) and (
            option_right is None or option_right not in action_mask.option_rights
        ):
            raise PaperAuthorizationError("paper option action requires an authorized call/put right")
    elif action in (OrderAction.OPEN_LONG_OPTION, OrderAction.CLOSE_LONG_OPTION):
        raise PaperAuthorizationError("option actions require OPTION instrument class")
    if notional_inr > action_mask.maximum_notional_inr or units > action_mask.maximum_units:
        raise PaperAuthorizationError("paper intent exceeds configured notional or unit limit")

    from financial_brain.research.strategy_identity import semantic_strategy_sha256

    body = {
        "grammar_sha256": grammar.sha256(),
        "semantic_trial_sha256": semantic_strategy_sha256(grammar),
        "authorization_sha256": authorization.sha256(),
        "action_mask_sha256": action_mask.sha256(),
        "hypothesis": hypothesis.value,
        "action": action.value,
        "market": market,
        "venue": venue,
        "instrument_id": instrument_id,
        "instrument_class": instrument_class.value,
        "option_right": option_right.value if option_right else None,
        "hedge_reference": hedge_reference.strip() if hedge_reference else None,
        "notional_inr": float(notional_inr),
        "units": float(units),
        "decision_date": decision_date.isoformat(),
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()
    return PaperAuthorizationReceipt(
        grammar.sha256(), semantic_strategy_sha256(grammar), authorization.sha256(), action_mask.sha256(),
        hypothesis, action, market, venue, instrument_id, instrument_class, option_right,
        hedge_reference.strip() if hedge_reference else None,
        float(notional_inr), float(units), decision_date, digest,
    )


__all__ = [
    "AuthorizationScope", "ExposureHypothesis", "MarketAuthorization", "OptionRight",
    "PaperActionMask", "PaperAuthorizationError", "PaperAuthorizationReceipt", "authorize_paper_action",
]
