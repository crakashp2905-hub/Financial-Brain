"""Paper execution rules and accounting separations (ALG-084..094).

Signals, intents, accepted orders, simulated fills and realised outcomes are separate types. Realised P&L requires a
fill record. Ambiguous intrabar paths take the adverse branch. Gaps through a stop fill at the adverse open. Nothing
here sends an order anywhere: these functions compute paper outcomes only.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from financial_brain.strategies.specs import decision_inputs_ok


class NoFillRecord(RuntimeError):
    """Realised P&L was requested without a ledger-backed fill (ALG-084)."""


@dataclass(frozen=True, slots=True)
class IntrabarPathPoint:
    """One tick/quote/depth observation from a single contiguous event source."""

    observed_at: datetime
    price: Decimal
    source_kind: str
    source_id: str
    sequence: int
    source_sha256: str

    def __post_init__(self) -> None:
        if (not isinstance(self.observed_at, datetime) or self.observed_at.tzinfo is None
                or self.observed_at.utcoffset() is None):
            raise ValueError("intrabar observations require timezone-aware timestamps")
        if self.source_kind not in {"TICK", "QUOTE", "DEPTH"} or not self.source_id.strip():
            raise ValueError("intrabar path requires tick/quote/depth source identity")
        if type(self.sequence) is not int or self.sequence < 0:
            raise ValueError("intrabar source sequence must be a nonnegative integer")
        if not re.fullmatch(r"[0-9a-f]{64}", self.source_sha256):
            raise ValueError("intrabar source hash must be lowercase SHA-256")
        try:
            price = self.price if isinstance(self.price, Decimal) else Decimal(str(self.price))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("intrabar price must be finite and positive") from exc
        if not price.is_finite() or price <= 0:
            raise ValueError("intrabar price must be finite and positive")
        object.__setattr__(self, "price", price)


def resolve_intrabar_with_path(
    *, bar_high: float, bar_low: float, stop: float, target: float, side: str,
    bar_start_at: datetime, bar_end_at: datetime,
    path: tuple[IntrabarPathPoint, ...] = (),
    ambiguity_policy: str = "ADVERSE_FIRST",
) -> str:
    """Resolve OHLC overlap only with both barriers in a contiguous, sourced tick path.

    Invalid/incomplete path evidence falls back to STOP under the default adverse policy,
    or UNRESOLVED when explicitly requested. This does not imply path coverage outside the
    events supplied; producers must provide a sequence-complete feed slice for the bar.
    """
    baseline = resolve_intrabar(bar_high, bar_low, stop, target, side=side)
    if side not in {"LONG", "SHORT"}:
        raise ValueError("side must be LONG or SHORT")
    if baseline != "STOP" or not (
            (bar_low <= stop <= bar_high and bar_low <= target <= bar_high)
            and decision_inputs_ok([bar_high, bar_low, stop, target]) == "OK"):
        return baseline
    if ambiguity_policy not in {"ADVERSE_FIRST", "UNRESOLVED"}:
        raise ValueError("ambiguity_policy must be ADVERSE_FIRST or UNRESOLVED")

    def fallback() -> str:
        return "STOP" if ambiguity_policy == "ADVERSE_FIRST" else "UNRESOLVED"

    if (not isinstance(bar_start_at, datetime) or not isinstance(bar_end_at, datetime)
            or bar_start_at.tzinfo is None or bar_start_at.utcoffset() is None
            or bar_end_at.tzinfo is None or bar_end_at.utcoffset() is None
            or bar_end_at <= bar_start_at or not isinstance(path, tuple) or len(path) < 2
            or any(not isinstance(point, IntrabarPathPoint) for point in path)):
        return fallback()
    ordered = sorted(path, key=lambda point: point.sequence)
    if tuple(ordered) != path:
        return fallback()
    first = path[0]
    previous_at = first.observed_at
    for index, point in enumerate(path):
        if (point.source_id != first.source_id or point.sequence != first.sequence + index
                or point.observed_at < previous_at or not bar_start_at <= point.observed_at <= bar_end_at):
            return fallback()
        previous_at = point.observed_at

    stop_index = next((i for i, point in enumerate(path) if
                       (point.price <= Decimal(str(stop)) if side == "LONG"
                        else point.price >= Decimal(str(stop)))), None)
    target_index = next((i for i, point in enumerate(path) if
                         (point.price >= Decimal(str(target)) if side == "LONG"
                          else point.price <= Decimal(str(target)))), None)
    if stop_index is None or target_index is None or stop_index == target_index:
        return fallback()
    return "STOP" if stop_index < target_index else "TARGET"


@dataclass(frozen=True)
class Signal:
    index: int
    side: str


@dataclass(frozen=True)
class Intent:
    signal: Signal
    quantity: int


@dataclass(frozen=True)
class AcceptedOrder:
    intent: Intent
    accepted_at: int


@dataclass(frozen=True)
class FillRecord:
    order: AcceptedOrder
    fill_index: int
    price: float
    quantity: int
    unfilled: int = 0
    cost: float = 0.0


@dataclass
class Outcome:
    fill: FillRecord | None
    realised: float | None = None
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class StopExitOutcome:
    """Observed or blocked stop exit, retaining risk for every unclosed share/contract."""

    status: str
    requested_quantity: int
    filled_quantity: int
    residual_quantity: int
    fill_price: float | None
    reason: str | None


def resolve_gap_halt_stop(*, open_price: float, stop: float, side: str,
                          position_quantity: int, executable_quantity: int,
                          exchange_halted: bool) -> StopExitOutcome:
    """Model a stop as non-guaranteed at a session gap or exchange halt.

    Only observed executable quantity may close the position. Halts and zero depth keep
    the entire position open; partial depth leaves the residual exposure explicit.
    """
    if (decision_inputs_ok([open_price, stop]) != "OK" or side not in {"LONG", "SHORT"}
            or type(position_quantity) is not int or position_quantity < 1
            or type(executable_quantity) is not int or executable_quantity < 0
            or type(exchange_halted) is not bool):
        raise ValueError("invalid gap/halt stop inputs")
    if exchange_halted:
        return StopExitOutcome("UNEXECUTABLE", position_quantity, 0, position_quantity,
                               None, "EXCHANGE_HALTED")
    filled = min(position_quantity, executable_quantity)
    if filled == 0:
        return StopExitOutcome("UNEXECUTABLE", position_quantity, 0, position_quantity,
                               None, "NO_OBSERVED_EXECUTABLE_DEPTH")
    price = stop_fill_price(open_price, stop, side=side)
    residual = position_quantity - filled
    return StopExitOutcome("PARTIAL" if residual else "FILLED", position_quantity,
                           filled, residual, price, "RESIDUAL_OPEN_RISK" if residual else None)


def realised_pnl(outcome: Outcome) -> float:
    """Realised P&L is only defined when the outcome has a fill (ALG-084)."""
    if outcome.fill is None or outcome.realised is None:
        raise NoFillRecord("no ledger-backed fill: realised P&L is undefined")
    return outcome.realised


def next_open_fill_index(signal_index: int) -> int:
    """A close-triggered signal fills no earlier than the following bar's open (ALG-085)."""
    return signal_index + 1


def resolve_intrabar(bar_high: float, bar_low: float, stop: float, target: float, *, side: str) -> str:
    """When both stop and target sit inside one bar, the order is unknown. Take the adverse branch (ALG-086)."""
    if decision_inputs_ok([bar_high, bar_low, stop, target]) != "OK":
        return "NO_FILL"
    if side == "LONG":
        hit_stop = bar_low <= stop
        hit_target = bar_high >= target
    else:
        hit_stop = bar_high >= stop
        hit_target = bar_low <= target
    if hit_stop and hit_target:
        return "STOP"  # adverse by rule; intrabar evidence would be required to do otherwise
    if hit_stop:
        return "STOP"
    if hit_target:
        return "TARGET"
    return "NONE"


def round_to_tick(price: float, tick: float, *, direction: str) -> float:
    """Round toward the adverse side of the tick grid (ALG-087)."""
    if tick <= 0 or decision_inputs_ok([price]) != "OK":
        raise ValueError("positive price and tick are required")
    steps = price / tick
    n = int(steps) if direction == "down" else -int(-steps // 1)
    return round(n * tick, 10)


def stop_fill_price(open_: float, stop: float, *, side: str, tick: float | None = None) -> float:
    """A gap through the stop fills at the open, which is the adverse executable price (ALG-087)."""
    if side == "LONG":
        price = min(open_, stop)
    else:
        price = max(open_, stop)
    if tick:
        price = round_to_tick(price, tick, direction="down" if side == "LONG" else "up")
    return price


def participation_fill(quantity: int, volume: float, cap: float) -> tuple[int, int]:
    """Fill at most ``cap`` of the bar's volume; the rest is unfilled and reported (ALG-088)."""
    if quantity < 0 or volume < 0 or not 0 <= cap <= 1:
        raise ValueError("invalid quantity, volume or cap")
    fillable = int(volume * cap)
    filled = min(quantity, fillable)
    return filled, quantity - filled


def must_flat(*, now_hhmm: str, flat_at: str, product: str, expiry: date | None, today: date) -> bool:
    """Intraday products are flat by the flat time. Expiring contracts are flat on or after expiry (ALG-057, ALG-089)."""
    if product == "CASH_EQUITY_INTRADAY":
        return now_hhmm >= flat_at
    if product in {"INDEX_FUTURES", "STOCK_FUTURES"}:
        if expiry is None:
            raise ValueError("futures need an expiry")
        return today >= expiry or now_hhmm >= flat_at
    raise ValueError("unknown product")


def viewer_summary(*, open_gross_mtm: float, closed_net: float, modelled_closeout_cost: float, capital_at_risk: float) -> dict[str, float]:
    """The four figures are returned separately; a total never adds open gross MTM to closed net (ALG-090)."""
    return {
        "open_gross_mtm": open_gross_mtm,
        "closed_net": closed_net,
        "modelled_closeout_cost": modelled_closeout_cost,
        "capital_at_risk": capital_at_risk,
    }


def coverage_score(observed: int, replay: int, fixed: int) -> dict[str, Any]:
    """Share of each cost input by source, with the exact denominator (ALG-092)."""
    total = observed + replay + fixed
    if total <= 0:
        return {"denominator": 0, "observed": 0.0, "replay": 0.0, "fixed": 0.0}
    return {"denominator": total, "observed": observed / total, "replay": replay / total, "fixed": fixed / total}


def usable_for_paper(meta: dict[str, Any]) -> bool:
    """A strategy missing its instrument or cost identity is unavailable, not silently run (ALG-093)."""
    return bool(meta.get("instrument")) and bool(meta.get("cost_model_version")) and bool(meta.get("spec_sha256"))


def monte_carlo_drill(seed: int, *, n: int = 100, gap_prob: float = 0.02, shock_scale: float = 3.0) -> dict[str, float]:
    """Repeatable synthetic gap and volatility drill under a fixed seed (ALG-094)."""
    rng = random.Random(seed)
    worst = 0.0
    gaps = 0
    for _ in range(n):
        r = rng.gauss(0.0, 0.01)
        if rng.random() < gap_prob:
            gaps += 1
            r -= shock_scale * 0.02
        worst = min(worst, r)
    return {"seed": float(seed), "gaps": float(gaps), "worst_return": worst}
