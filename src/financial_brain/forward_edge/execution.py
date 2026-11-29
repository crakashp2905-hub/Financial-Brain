"""Offline, conservative paper execution model (FE-0055 .. FE-0068). Simulation only: nothing here reaches a broker.

Rules enforced:
* A fill may use only quotes available at or after ``decision + latency`` (no earlier prices, no hindsight range).
* A marketable buy fills at the ask, a marketable sell at the bid, tick-rounded against the trader, capped by the
  visible size. Mid-price fills do not exist.
* A passive limit fills only when a trade prints strictly through the limit after the decision; touching is not a
  fill, and the unknown queue position is disclosed on every result.
* Partial fills, price-band rejects and freeze-quantity slicing are explicit outcomes. NO_TRADE and MISSED are
  recorded states, never missing rows.
* Fees come from an effective-dated schedule supplied as data (no rates hardcoded here); rounding to paise happens
  once, at the end.
* Receipts carry their fidelity (SIMULATED_QUOTE, SIMULATED_BAR, OBSERVED_BROKER); fidelities are never summed together.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, Decimal

CENT = Decimal("0.01")


class ExecutionError(ValueError):
    pass


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ExecutionError("timestamps must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class Quote:
    available_utc: datetime
    bid: Decimal
    ask: Decimal
    bid_qty: int
    ask_qty: int
    source: str = "UNSPECIFIED"
    exchange: str = "UNSPECIFIED"
    event_id: str | None = None
    evidence_id: str | None = None


@dataclass(frozen=True)
class OrderIntent:
    instrument: str
    side: str  # BUY or SELL
    quantity: int
    decision_utc: datetime
    tick: Decimal
    limit: Decimal | None = None

    def __post_init__(self) -> None:
        if self.side not in ("BUY", "SELL"):
            raise ExecutionError("side must be BUY or SELL")
        if type(self.quantity) is not int or self.quantity <= 0:
            raise ExecutionError("quantity must be a positive integer")
        if self.tick <= 0:
            raise ExecutionError("tick must be positive")
        _aware(self.decision_utc)


@dataclass(frozen=True)
class ExecResult:
    status: str  # FILLED, PARTIAL, MISSED, REJECTED, NO_TRADE
    filled_qty: int
    avg_price: Decimal | None
    reason: str
    fidelity: str = "SIMULATED_QUOTE"
    queue_position_known: bool = True
    quote_provenance_hash: str | None = None
    quote_available_utc: datetime | None = None
    quote_source: str | None = None
    quote_exchange: str | None = None
    quote_event_id: str | None = None
    quote_evidence_id: str | None = None

    @property
    def simulation_fidelity(self) -> str:
        return "OBSERVED_QUOTE_SIM" if self.fidelity == "SIMULATED_QUOTE" else self.fidelity

    def as_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "filled_qty": self.filled_qty,
            "avg_price": str(self.avg_price) if self.avg_price is not None else None,
            "reason": self.reason,
            "fidelity": self.fidelity,
            "simulation_fidelity": self.simulation_fidelity,
            "quote_provenance_hash": self.quote_provenance_hash,
            "quote_available_utc": self.quote_available_utc.isoformat() if self.quote_available_utc else None,
            "quote_source": self.quote_source,
            "quote_exchange": self.quote_exchange,
            "quote_event_id": self.quote_event_id,
            "quote_evidence_id": self.quote_evidence_id,
            "queue_position_known": self.queue_position_known,
        }


# ---- FE-0055: one canonical intent, whichever engine produced the signal ----

def intent_from_signal(signal: dict, *, tick: Decimal) -> OrderIntent:
    """Adapter: a plain signal dict (from any engine) becomes the single canonical order intent."""
    return OrderIntent(instrument=str(signal["instrument"]), side=str(signal["side"]), quantity=int(signal["quantity"]),
                       decision_utc=signal["decision_utc"], tick=tick,
                       limit=Decimal(str(signal["limit"])) if signal.get("limit") is not None else None)


# ---- FE-0056 .. FE-0059 ----

def round_to_tick(price: Decimal, tick: Decimal, *, against_buyer: bool) -> Decimal:
    mode = ROUND_CEILING if against_buyer else ROUND_FLOOR
    return (price / tick).to_integral_value(rounding=mode) * tick


def earliest_quote(quotes: list[Quote], decision_utc: datetime, latency: timedelta) -> Quote | None:
    cutoff = _aware(decision_utc) + latency
    later = [q for q in quotes if _aware(q.available_utc) >= cutoff]
    return min(later, key=lambda q: _aware(q.available_utc)) if later else None


def marketable_limit(intent: OrderIntent, quotes: list[Quote], latency: timedelta,
                     price_band: tuple[Decimal, Decimal] | None = None) -> ExecResult:
    q = earliest_quote(quotes, intent.decision_utc, latency)
    if q is None:
        return ExecResult("MISSED", 0, None, "NO_QUOTE_AFTER_LATENCY")
    if (not isinstance(q.bid, Decimal) or not isinstance(q.ask, Decimal)
            or not q.bid.is_finite() or not q.ask.is_finite()
            or q.bid <= 0 or q.ask <= q.bid
            or type(q.bid_qty) is not int or type(q.ask_qty) is not int
            or q.bid_qty <= 0 or q.ask_qty <= 0):
        return ExecResult("MISSED", 0, None, "INVALID_OR_MISSING_TWO_SIDED_QUOTE")
    if intent.side == "BUY":
        price, size = round_to_tick(q.ask, intent.tick, against_buyer=True), q.ask_qty
        if intent.limit is not None and price > intent.limit:
            return ExecResult("MISSED", 0, None, "LIMIT_NOT_MARKETABLE")
    else:
        price, size = round_to_tick(q.bid, intent.tick, against_buyer=False), q.bid_qty
        if intent.limit is not None and price < intent.limit:
            return ExecResult("MISSED", 0, None, "LIMIT_NOT_MARKETABLE")
    if price_band is not None and not (price_band[0] <= price <= price_band[1]):
        return ExecResult("REJECTED", 0, None, "PRICE_BAND")
    filled = min(intent.quantity, size)
    if filled <= 0:
        return ExecResult("MISSED", 0, None, "NO_VISIBLE_SIZE")
    provenance = {
        "available_utc": _aware(q.available_utc).isoformat(),
        "bid": str(q.bid),
        "ask": str(q.ask),
        "bid_qty": q.bid_qty,
        "ask_qty": q.ask_qty,
        "source": q.source,
        "exchange": q.exchange,
    }
    if q.event_id is not None:
        provenance["event_id"] = q.event_id
    if q.evidence_id is not None:
        provenance["evidence_id"] = q.evidence_id
    quote_hash = hashlib.sha256(json.dumps(provenance, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return ExecResult("FILLED" if filled == intent.quantity else "PARTIAL", filled, price,
                      "AT_TOUCH" if filled == intent.quantity else "VISIBLE_SIZE_CAP",
                      quote_provenance_hash=quote_hash, quote_available_utc=_aware(q.available_utc),
                      quote_source=q.source, quote_exchange=q.exchange,
                      quote_event_id=q.event_id, quote_evidence_id=q.evidence_id)


def passive_limit(intent: OrderIntent, trades: list[tuple[datetime, Decimal, int]],
                  latency: timedelta) -> ExecResult:
    """Conservative: fills only on a print strictly through the limit; touching is not a fill."""
    if intent.limit is None:
        raise ExecutionError("a passive order needs a limit")
    cutoff = _aware(intent.decision_utc) + latency
    remaining = intent.quantity
    cost = Decimal(0)
    for ts, price, qty in sorted(trades, key=lambda t: _aware(t[0])):
        if _aware(ts) < cutoff or remaining == 0:
            continue
        through = price < intent.limit if intent.side == "BUY" else price > intent.limit
        if through:
            take = min(remaining, qty)
            remaining -= take
            cost += intent.limit * take  # filled at the limit, never at the better printed price
    filled = intent.quantity - remaining
    if filled == 0:
        return ExecResult("MISSED", 0, None, "NO_TRADE_THROUGH_LIMIT", queue_position_known=False)
    return ExecResult("FILLED" if remaining == 0 else "PARTIAL", filled, (cost / filled).quantize(Decimal("0.0001")),
                      "TRADED_THROUGH", queue_position_known=False)


def apply_adverse_selection(result: ExecResult, side: str, bps: Decimal) -> ExecResult:
    """Passive fills are worse on average: shift the average price against the trader by ``bps``."""
    if result.avg_price is None:
        return result
    sign = Decimal(1) if side == "BUY" else Decimal(-1)
    shifted = result.avg_price * (Decimal(1) + sign * bps / Decimal(10_000))
    return ExecResult(result.status, result.filled_qty, shifted, result.reason + "+ADVERSE", result.fidelity,
                      result.queue_position_known, result.quote_provenance_hash,
                      result.quote_available_utc, result.quote_source, result.quote_exchange,
                      result.quote_event_id, result.quote_evidence_id)


def slice_for_freeze(quantity: int, freeze_qty: int) -> list[int]:
    if quantity <= 0 or freeze_qty <= 0:
        raise ExecutionError("quantity and freeze quantity must be positive")
    full, rest = divmod(quantity, freeze_qty)
    return [freeze_qty] * full + ([rest] if rest else [])


# ---- FE-0060 effective-dated costs (rates are data, supplied by the owner) ----

@dataclass(frozen=True)
class CostRule:
    effective_from: date
    brokerage_bps: Decimal
    exchange_bps: Decimal
    stt_bps_buy: Decimal
    stt_bps_sell: Decimal
    stamp_bps_buy: Decimal
    gst_fraction: Decimal  # applied to brokerage + exchange charges


@dataclass(frozen=True)
class CostSchedule:
    rules: dict[str, tuple[CostRule, ...]] = field(default_factory=dict)

    def rule_for(self, segment: str, day: date) -> CostRule:
        eligible = [r for r in self.rules.get(segment, ()) if r.effective_from <= day]
        if not eligible:
            raise ExecutionError(f"no cost rule effective for {segment} on {day}")
        return max(eligible, key=lambda r: r.effective_from)

    def charges(self, segment: str, side: str, notional: Decimal, day: date) -> dict[str, Decimal]:
        r = self.rule_for(segment, day)
        bps = Decimal(10_000)
        brokerage = notional * r.brokerage_bps / bps
        exchange = notional * r.exchange_bps / bps
        stt = notional * (r.stt_bps_buy if side == "BUY" else r.stt_bps_sell) / bps
        stamp = notional * r.stamp_bps_buy / bps if side == "BUY" else Decimal(0)
        gst = (brokerage + exchange) * r.gst_fraction
        total = brokerage + exchange + stt + stamp + gst
        out = {"brokerage": brokerage, "exchange": exchange, "stt": stt, "stamp": stamp, "gst": gst}
        out = {k: v.quantize(CENT, rounding=ROUND_HALF_EVEN) for k, v in out.items()}
        out["total"] = total.quantize(CENT, rounding=ROUND_HALF_EVEN)  # rounded once from unrounded parts
        return out


# ---- FE-0061 stress ----

def stress_net(gross_pnl: Decimal, costs: Decimal, slippage: Decimal,
               multipliers: tuple[Decimal, ...] = (Decimal(1), Decimal("1.5"), Decimal(2))) -> dict[Decimal, Decimal]:
    return {m: gross_pnl - m * (costs + slippage) for m in multipliers}


def positive_scenarios(stressed: dict[Decimal, Decimal]) -> list[Decimal]:
    return sorted(m for m, v in stressed.items() if v > 0)


# ---- FE-0062 options, FE-0064 FX ----

def multi_leg_executable(legs: list[tuple[Decimal | None, Decimal | None, int, int]]) -> tuple[bool, str]:
    """Every leg needs a two-sided, sized, uncrossed quote; one missing leg makes the whole structure non-executable."""
    for i, (bid, ask, bq, aq) in enumerate(legs):
        if bid is None or ask is None:
            return False, f"LEG_{i}_ONE_SIDED"
        if bid <= 0 or ask < bid:
            return False, f"LEG_{i}_INVALID"
        if bq <= 0 or aq <= 0:
            return False, f"LEG_{i}_NO_DEPTH"
    return True, "EXECUTABLE"


def margin_or_blocked(exchange_margin: Decimal | None) -> tuple[str, Decimal | None]:
    """Margin comes from the exchange/broker only; a theoretical figure is never substituted."""
    if exchange_margin is None:
        return "BLOCKED_NO_OFFICIAL_MARGIN", None
    return "OK", exchange_margin


def fx_execution_allowed() -> bool:
    """Simulation only: no global spot FX execution is implied anywhere."""
    return False


# ---- FE-0065 receipts with fidelity ----

FIDELITIES = frozenset({"SIMULATED_QUOTE", "SIMULATED_BAR", "OBSERVED_BROKER"})


class MixedFidelity(ExecutionError):
    pass


@dataclass(frozen=True)
class ExecutionReceipt:
    order_ref: str
    fidelity: str
    quantity: int
    price: Decimal

    @property
    def simulation_fidelity(self) -> str:
        return {
            "SIMULATED_QUOTE": "OBSERVED_QUOTE_SIM",
            "SIMULATED_BAR": "BAR_PROXY_SIM",
            "OBSERVED_BROKER": "OBSERVED_BROKER",
        }[self.fidelity]

    def as_dict(self) -> dict[str, object]:
        return {
            "order_ref": self.order_ref,
            "fidelity": self.fidelity,
            "simulation_fidelity": self.simulation_fidelity,
            "quantity": self.quantity,
            "price": str(self.price),
        }

    def __post_init__(self) -> None:
        if self.fidelity not in FIDELITIES:
            raise ExecutionError("unknown fidelity")


def totals_by_fidelity(receipts: list[ExecutionReceipt]) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for r in receipts:
        out[r.fidelity] = out.get(r.fidelity, Decimal(0)) + r.quantity * r.price
    return out


def totals_by_simulation_fidelity(receipts: list[ExecutionReceipt]) -> dict[str, Decimal]:
    """Return notional partitioned by canonical execution provenance labels."""
    out: dict[str, Decimal] = {}
    for receipt in receipts:
        fidelity = receipt.simulation_fidelity
        out[fidelity] = out.get(fidelity, Decimal(0)) + receipt.quantity * receipt.price
    return out


def combined_total(receipts: list[ExecutionReceipt]) -> Decimal:
    if len({r.fidelity for r in receipts}) > 1:
        raise MixedFidelity("fills of different fidelity are never aggregated as equivalent")
    return sum((r.quantity * r.price for r in receipts), Decimal(0))


# ---- FE-0066 fill uncertainty ----

def fill_bounds(side: str, quotes: list[Quote]) -> tuple[Decimal, Decimal, Decimal]:
    """(best, expected, worst) execution price over the quotes inside the latency uncertainty window."""
    if not quotes:
        raise ExecutionError("no quotes in the window")
    if side == "BUY":
        prices = [q.ask for q in quotes]
        return min(prices), sum(prices) / Decimal(len(prices)), max(prices)
    prices = [q.bid for q in quotes]
    return max(prices), sum(prices) / Decimal(len(prices)), min(prices)


# ---- FE-0067 post-trade identity ----

def identity_holds(*, cash_before: Decimal, cash_after: Decimal, position_before: int, position_after: int,
                   side: str, quantity: int, price: Decimal, charges: Decimal) -> bool:
    signed = quantity if side == "BUY" else -quantity
    cash_delta = -price * quantity - charges if side == "BUY" else price * quantity - charges
    return (position_after - position_before == signed and
            (cash_after - cash_before).quantize(CENT) == cash_delta.quantize(CENT))


# ---- FE-0068 outage is an explicit positive outcome ----

def execute_or_no_trade(feed_ok: bool, reasons: list[str], intent: OrderIntent, quotes: list[Quote],
                        latency: timedelta) -> ExecResult:
    if not feed_ok:
        return ExecResult("NO_TRADE", 0, None, "+".join(sorted(reasons)) or "FEED_NOT_OK")
    return marketable_limit(intent, quotes, latency)
