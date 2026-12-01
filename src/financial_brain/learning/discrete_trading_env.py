"""Fail-closed discrete cash-equity paper environment for offline policy work."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from enum import StrEnum
from types import MappingProxyType
from typing import Mapping

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CENT = Decimal("0.01")


class DiscreteTradingError(ValueError):
    """Invalid paper state, quote, action support, or accounting transition."""


class DiscreteAction(StrEnum):
    HOLD = "HOLD"
    ENTER = "ENTER"
    REDUCE = "REDUCE"
    EXIT = "EXIT"
    CASH = "CASH"


def _decimal(value: object, name: str) -> Decimal:
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise DiscreteTradingError(f"{name} must be decimal") from exc
    if not amount.is_finite():
        raise DiscreteTradingError(f"{name} must be finite")
    return amount


def _aware(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DiscreteTradingError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _hash(value: str, name: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise DiscreteTradingError(f"{name} must be lowercase SHA-256")
    return value


@dataclass(frozen=True, slots=True)
class DiscreteTradingConfig:
    initial_cash: Decimal
    lot_size: int = 1
    maximum_quantity: int = 1000
    maximum_position_fraction: Decimal = Decimal("0.25")
    maximum_quote_age_seconds: int = 2
    commission_bps: Decimal = Decimal("1.0")
    tax_bps: Decimal = Decimal("0.5")
    slippage_bps: Decimal = Decimal("1.0")

    def __post_init__(self) -> None:
        cash = _decimal(self.initial_cash, "initial_cash")
        position_limit = _decimal(self.maximum_position_fraction, "maximum_position_fraction")
        fees = tuple(_decimal(getattr(self, name), name)
                     for name in ("commission_bps", "tax_bps", "slippage_bps"))
        if cash <= 0 or type(self.lot_size) is not int or self.lot_size < 1:
            raise DiscreteTradingError("positive initial cash and lot size are required")
        if type(self.maximum_quantity) is not int or self.maximum_quantity < self.lot_size:
            raise DiscreteTradingError("maximum quantity must be at least one lot")
        if type(self.maximum_quote_age_seconds) is not int or self.maximum_quote_age_seconds < 0:
            raise DiscreteTradingError("maximum quote age must be nonnegative seconds")
        if not 0 < position_limit <= 1 or any(value < 0 for value in fees):
            raise DiscreteTradingError("position limit and transaction costs are out of range")
        object.__setattr__(self, "initial_cash", cash.quantize(_CENT))
        object.__setattr__(self, "maximum_position_fraction", position_limit)
        for name, value in zip(("commission_bps", "tax_bps", "slippage_bps"), fees, strict=True):
            object.__setattr__(self, name, value)


@dataclass(frozen=True, slots=True)
class DiscreteMarketQuote:
    instrument_id: str
    bid: Decimal
    ask: Decimal
    exchange_at: datetime
    received_at: datetime
    available_at: datetime
    source_id: str
    source_event_sha256: str
    quote_backed: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, str) or not self.instrument_id.strip():
            raise DiscreteTradingError("instrument identity is required")
        bid, ask = _decimal(self.bid, "bid"), _decimal(self.ask, "ask")
        if bid <= 0 or ask < bid:
            raise DiscreteTradingError("quote must have positive non-crossed bid and ask")
        exchange = _aware(self.exchange_at, "exchange_at")
        received = _aware(self.received_at, "received_at")
        available = _aware(self.available_at, "available_at")
        if exchange > received or received > available:
            raise DiscreteTradingError("quote exchange, receipt, and availability clocks are inconsistent")
        if not isinstance(self.source_id, str) or not self.source_id.strip():
            raise DiscreteTradingError("quote source identity is required")
        _hash(self.source_event_sha256, "source_event_sha256")
        if type(self.quote_backed) is not bool or not self.quote_backed:
            raise DiscreteTradingError("paper fills require quote-backed input")
        object.__setattr__(self, "bid", bid)
        object.__setattr__(self, "ask", ask)
        object.__setattr__(self, "exchange_at", exchange)
        object.__setattr__(self, "received_at", received)
        object.__setattr__(self, "available_at", available)


@dataclass(frozen=True, slots=True)
class DiscreteAccountState:
    cash: Decimal
    quantity: int
    mark_price: Decimal
    equity: Decimal
    halted: bool = False


@dataclass(frozen=True, slots=True)
class DiscreteStepResult:
    action: DiscreteAction
    feasible_actions: tuple[DiscreteAction, ...]
    before: DiscreteAccountState
    after: DiscreteAccountState
    fill_quantity: int
    fill_price: Decimal | None
    gross_pnl: Decimal
    transaction_costs: Decimal
    net_pnl: Decimal
    reward_bps: Decimal
    quote_sha256: str
    receipt_sha256: str

    def as_dict(self) -> Mapping[str, object]:
        return MappingProxyType({
            "action": self.action.value,
            "feasible_actions": tuple(action.value for action in self.feasible_actions),
            "cash_before": str(self.before.cash), "cash_after": str(self.after.cash),
            "quantity_before": self.before.quantity, "quantity_after": self.after.quantity,
            "fill_quantity": self.fill_quantity,
            "fill_price": str(self.fill_price) if self.fill_price is not None else None,
            "gross_pnl": str(self.gross_pnl), "transaction_costs": str(self.transaction_costs),
            "net_pnl": str(self.net_pnl), "reward_bps": str(self.reward_bps),
            "quote_sha256": self.quote_sha256, "receipt_sha256": self.receipt_sha256,
        })


class DiscretePaperEnvironment:
    """One instrument/one unit-tranche paper book with explicit five-action support."""

    def __init__(self, *, instrument_id: str, config: DiscreteTradingConfig,
                 initial_mark: Decimal) -> None:
        if not isinstance(instrument_id, str) or not instrument_id.strip():
            raise DiscreteTradingError("instrument identity is required")
        if not isinstance(config, DiscreteTradingConfig):
            raise DiscreteTradingError("typed environment configuration is required")
        mark = _decimal(initial_mark, "initial_mark")
        if mark <= 0:
            raise DiscreteTradingError("initial mark must be positive")
        self.instrument_id = instrument_id
        self.config = config
        self._state = DiscreteAccountState(config.initial_cash, 0, mark, config.initial_cash)

    @property
    def state(self) -> DiscreteAccountState:
        return self._state

    def feasible_actions(self, quote: DiscreteMarketQuote, *, decision_at: datetime) -> tuple[DiscreteAction, ...]:
        self._validate_quote(quote, decision_at)
        state = self._marked_state(quote)
        actions: list[DiscreteAction] = [DiscreteAction.HOLD]
        if state.quantity == 0:
            actions.append(DiscreteAction.CASH)
        else:
            actions.append(DiscreteAction.EXIT)
            if state.quantity > self.config.lot_size:
                actions.append(DiscreteAction.REDUCE)
        if self._can_enter(state, quote):
            actions.append(DiscreteAction.ENTER)
        return tuple(actions)

    def step(self, action: DiscreteAction, quote: DiscreteMarketQuote, *,
             decision_at: datetime) -> DiscreteStepResult:
        if not isinstance(action, DiscreteAction):
            raise DiscreteTradingError("action must be one of the discrete action enum values")
        decision = _aware(decision_at, "decision_at")
        feasible = self.feasible_actions(quote, decision_at=decision)
        if action not in feasible:
            raise DiscreteTradingError("requested action is outside current feasible support")
        before = self._marked_state(quote)
        prior_equity = self._state.equity
        quantity = 0
        fill_price: Decimal | None = None
        costs = Decimal(0)
        cash = before.cash
        held = before.quantity
        if action is DiscreteAction.ENTER:
            quantity = self.config.lot_size
            fill_price = quote.ask * (1 + self.config.slippage_bps / Decimal(10_000))
            costs = self._trade_cost(fill_price, quantity, quote, buy=True)
            cash -= fill_price * quantity + self._fee(fill_price, quantity)
            held += quantity
        elif action in {DiscreteAction.REDUCE, DiscreteAction.EXIT}:
            quantity = (min(self.config.lot_size, held) if action is DiscreteAction.REDUCE else held)
            fill_price = quote.bid * (1 - self.config.slippage_bps / Decimal(10_000))
            costs = self._trade_cost(fill_price, quantity, quote, buy=False)
            cash += fill_price * quantity - self._fee(fill_price, quantity)
            held -= quantity
        after_equity = (cash + held * quote_mid(quote)).quantize(_CENT)
        after = DiscreteAccountState(cash.quantize(_CENT), held, quote_mid(quote), after_equity)
        net = (after.equity - prior_equity).quantize(_CENT)
        gross = (net + costs).quantize(_CENT)
        reward = ((net / prior_equity) * Decimal(10_000)).quantize(Decimal("0.0001"))
        quote_hash = _quote_hash(quote)
        body = {
            "schema": "fb.learning.discrete_paper_step.v1", "instrument_id": self.instrument_id,
            "decision_at": decision.isoformat(), "action": action.value,
            "feasible_actions": [item.value for item in feasible],
            "before": {"cash": str(before.cash), "quantity": before.quantity, "equity": str(before.equity)},
            "after": {"cash": str(after.cash), "quantity": after.quantity, "equity": str(after.equity)},
            "fill_quantity": quantity, "fill_price": str(fill_price) if fill_price is not None else None,
            "gross_pnl": str(gross), "transaction_costs": str(costs), "net_pnl": str(net),
            "reward_bps": str(reward), "quote_sha256": quote_hash,
        }
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                           allow_nan=False).encode()).hexdigest()
        self._state = after
        return DiscreteStepResult(action, feasible, before, after, quantity, fill_price,
                                  gross, costs.quantize(_CENT), net, reward, quote_hash, digest)

    def _validate_quote(self, quote: DiscreteMarketQuote, decision_at: datetime) -> None:
        if not isinstance(quote, DiscreteMarketQuote) or quote.instrument_id != self.instrument_id:
            raise DiscreteTradingError("quote instrument must match the paper book")
        decision = _aware(decision_at, "decision_at")
        age = (decision - quote.available_at).total_seconds()
        if age < 0 or age > self.config.maximum_quote_age_seconds:
            raise DiscreteTradingError("quote is future-dated or stale at decision time")

    def _marked_state(self, quote: DiscreteMarketQuote) -> DiscreteAccountState:
        mid = quote_mid(quote)
        equity = (self._state.cash + self._state.quantity * mid).quantize(_CENT)
        return DiscreteAccountState(self._state.cash, self._state.quantity, mid, equity, self._state.halted)

    def _can_enter(self, state: DiscreteAccountState, quote: DiscreteMarketQuote) -> bool:
        quantity = state.quantity + self.config.lot_size
        fill_price = quote.ask * (1 + self.config.slippage_bps / Decimal(10_000))
        value = quantity * fill_price
        costs = self._fee(fill_price, self.config.lot_size)
        return (quantity <= self.config.maximum_quantity
                and value <= state.equity * self.config.maximum_position_fraction
                and value + costs <= state.cash)

    def _fee(self, price: Decimal, quantity: int) -> Decimal:
        rate = (self.config.commission_bps + self.config.tax_bps) / Decimal(10_000)
        return (price * quantity * rate).quantize(_CENT, rounding=ROUND_DOWN)

    def _trade_cost(self, fill_price: Decimal, quantity: int,
                    quote: DiscreteMarketQuote, *, buy: bool) -> Decimal:
        mid = quote_mid(quote)
        execution_shortfall = ((fill_price - mid) if buy else (mid - fill_price)) * quantity
        return (execution_shortfall + self._fee(fill_price, quantity)).quantize(
            _CENT, rounding=ROUND_DOWN)


def quote_mid(quote: DiscreteMarketQuote) -> Decimal:
    return ((quote.bid + quote.ask) / Decimal(2)).quantize(_CENT)


def _quote_hash(quote: DiscreteMarketQuote) -> str:
    body = {
        "instrument_id": quote.instrument_id, "bid": str(quote.bid), "ask": str(quote.ask),
        "exchange_at": quote.exchange_at.isoformat(), "received_at": quote.received_at.isoformat(),
        "available_at": quote.available_at.isoformat(), "source_id": quote.source_id,
        "source_event_sha256": quote.source_event_sha256,
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


__all__ = ["DiscreteAccountState", "DiscreteAction", "DiscreteMarketQuote", "DiscretePaperEnvironment",
           "DiscreteStepResult", "DiscreteTradingConfig", "DiscreteTradingError"]
