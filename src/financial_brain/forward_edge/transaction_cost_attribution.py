"""Receipt-to-quote decomposition of paper execution cost and market movement."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from collections.abc import Mapping
from typing import Any

from financial_brain.forward_edge.market_events import EventKind, MarketEvent


class TransactionCostAttributionError(ValueError):
    """Fill or fee evidence is insufficient for a reconciled attribution."""


_FEE_COMPONENTS = ("brokerage", "stt", "exchange", "sebi", "stamp", "gst", "dp")


def _decimal(value: Any, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise TransactionCostAttributionError(f"{field} must be decimal") from exc
    if not result.is_finite():
        raise TransactionCostAttributionError(f"{field} must be finite")
    return result


def _price(event: MarketEvent) -> tuple[Decimal, Decimal]:
    bid, ask = _decimal(event.payload.get("bid"), "bid"), _decimal(event.payload.get("ask"), "ask")
    if bid <= 0 or ask < bid:
        raise TransactionCostAttributionError("quote must have positive uncrossed bid and ask")
    return bid, ask


def _levels(event: MarketEvent, side: str) -> tuple[tuple[Decimal, int], ...]:
    depth = event.payload.get("depth")
    key = "sell" if side == "BUY" else "buy"
    raw = depth.get(key) if isinstance(depth, Mapping) else None
    if not isinstance(raw, (tuple, list)) or not raw:
        raise TransactionCostAttributionError("arrival quote needs the opposing displayed depth")
    levels = []
    for level in raw:
        if isinstance(level, Mapping):
            price_raw, quantity_raw = level.get("price"), level.get("quantity")
        elif isinstance(level, (tuple, list)) and len(level) == 2:
            price_raw, quantity_raw = level
        else:
            raise TransactionCostAttributionError("malformed quote depth level")
        price = _decimal(price_raw, "depth price")
        if type(quantity_raw) is not int or quantity_raw <= 0 or price <= 0:
            raise TransactionCostAttributionError("depth price and integer quantity must be positive")
        levels.append((price, quantity_raw))
    return tuple(levels)


def _walk_vwap(levels: tuple[tuple[Decimal, int], ...], quantity: int) -> Decimal:
    remaining = quantity
    notional = Decimal(0)
    for price, visible in levels:
        taken = min(remaining, visible)
        notional += price * taken
        remaining -= taken
        if remaining == 0:
            return notional / quantity
    raise TransactionCostAttributionError("arrival displayed depth does not cover the actual filled quantity")


def attribute_transaction_costs(*, decision_quote: MarketEvent, arrival_quote: MarketEvent,
                                decision_at: datetime, fill_receipt: dict[str, Any]) -> dict[str, object]:
    """Reconcile fill shortfall into quote movement, depth, slippage and itemized fees.

    Signed price effects are costs when positive and price improvement when negative.
    Fees are additional and sourced from the exact paper execution receipt.
    """
    if (not isinstance(decision_quote, MarketEvent) or not isinstance(arrival_quote, MarketEvent)
            or decision_quote.kind is not EventKind.QUOTE or arrival_quote.kind is not EventKind.QUOTE):
        raise TransactionCostAttributionError("decision and arrival quote events are required")
    if (decision_quote.instrument_id != arrival_quote.instrument_id
            or decision_quote.venue != arrival_quote.venue):
        raise TransactionCostAttributionError("decision and arrival quotes must identify the same instrument and venue")
    if (decision_at.tzinfo is None or decision_at.utcoffset() is None
            or decision_quote.available_at > decision_at or decision_quote.event_time > decision_at
            or arrival_quote.available_at < decision_at):
        raise TransactionCostAttributionError("quote availability must respect decision-time ordering")
    if not decision_quote.evidence_id or not arrival_quote.evidence_id:
        raise TransactionCostAttributionError("both quotes require evidence IDs")
    if not isinstance(fill_receipt, dict):
        raise TransactionCostAttributionError("paper fill receipt is required")
    try:
        side = fill_receipt["side"]
        quantity = fill_receipt["filled_quantity"]
        fill_price = _decimal(fill_receipt["average_price"], "average fill price")
        filled_at = datetime.fromisoformat(str(fill_receipt["simulated_at"]))
        provenance = fill_receipt["quote_provenance"]
        cost_items = fill_receipt["cost_items"]
        charges = _decimal(fill_receipt["charges_inr"], "total receipt charges")
    except (KeyError, TypeError, ValueError) as exc:
        raise TransactionCostAttributionError("fill receipt lacks fill clocks, quote or itemized fee evidence") from exc
    if (side not in {"BUY", "SELL"} or type(quantity) is not int or quantity < 1
            or fill_price <= 0 or filled_at.tzinfo is None or filled_at.utcoffset() is None
            or filled_at.astimezone(timezone.utc) < arrival_quote.available_at):
        raise TransactionCostAttributionError("fill side, quantity, price or clock is invalid")
    if (not isinstance(provenance, dict) or provenance.get("event_id") != arrival_quote.event_id
            or provenance.get("event_sha256") != arrival_quote.sha256()
            or provenance.get("evidence_id") != arrival_quote.evidence_id):
        raise TransactionCostAttributionError("arrival quote must match the fill receipt's exact event evidence")
    if not isinstance(cost_items, list) or not cost_items or charges < 0:
        raise TransactionCostAttributionError("receipt must have non-negative itemized cost evidence")
    fees = {name: Decimal(0) for name in _FEE_COMPONENTS}
    scheduled_impact = Decimal(0)
    other_costs = Decimal(0)
    receipt_itemized_total = Decimal(0)
    for item in cost_items:
        if not isinstance(item, dict):
            raise TransactionCostAttributionError("cost item must be an object")
        amount = _decimal(item.get("total"), "itemized cost total")
        if amount < 0:
            raise TransactionCostAttributionError("itemized cost cannot be negative")
        receipt_itemized_total += amount
        if item.get("type") == "SIMULATED_ADVERSE_SELECTION":
            other_costs += amount
            continue
        if any(name not in item for name in (*_FEE_COMPONENTS, "impact")):
            raise TransactionCostAttributionError("scheduled fee item lacks a named cost component")
        for name in _FEE_COMPONENTS:
            fees[name] += _decimal(item.get(name, 0), name)
        scheduled_impact += _decimal(item.get("impact", 0), "scheduled impact")
    itemized = sum(fees.values(), Decimal(0)) + scheduled_impact + other_costs
    if receipt_itemized_total != charges or abs(itemized - charges) > Decimal("0.01"):
        raise TransactionCostAttributionError("fee components do not reconcile to receipt charges")

    decision_bid, decision_ask = _price(decision_quote)
    arrival_bid, arrival_ask = _price(arrival_quote)
    decision_mid = (decision_bid + decision_ask) / 2
    arrival_mid = (arrival_bid + arrival_ask) / 2
    arrival_touch = arrival_ask if side == "BUY" else arrival_bid
    sign = Decimal(1) if side == "BUY" else Decimal(-1)
    raw_vwap = _walk_vwap(_levels(arrival_quote, side), quantity)
    spread = sign * (arrival_touch - arrival_mid) * quantity
    market_movement = sign * (arrival_mid - decision_mid) * quantity
    depth_impact = sign * (raw_vwap - arrival_touch) * quantity
    simulator_slippage = sign * (fill_price - raw_vwap) * quantity
    gross_price_shortfall = sign * (fill_price - decision_mid) * quantity
    bridge = spread + market_movement + depth_impact + simulator_slippage
    if abs(gross_price_shortfall - bridge) > Decimal("0.00000001"):
        raise TransactionCostAttributionError("price shortfall components do not reconcile to the fill")
    body: dict[str, object] = {
        "schema": "fb.transaction-cost-attribution.v1",
        "order_id": fill_receipt.get("order_id"), "side": side,
        "instrument_id": decision_quote.instrument_id, "venue": decision_quote.venue,
        "filled_quantity": quantity, "decision_at": decision_at.astimezone(timezone.utc).isoformat(),
        "filled_at": filled_at.astimezone(timezone.utc).isoformat(),
        "price_effects_inr": {"quoted_spread": str(spread), "market_movement": str(market_movement),
                              "displayed_depth_impact": str(depth_impact),
                              "simulator_slippage": str(simulator_slippage),
                              "gross_price_shortfall_vs_decision_mid": str(gross_price_shortfall),
                              "bridge_reconciles": True},
        "fees_inr": {**{name: str(value) for name, value in fees.items()},
                     "scheduled_impact": str(scheduled_impact),
                     "simulated_adverse_selection": str(other_costs),
                     "total": str(charges)},
        "total_cost_vs_decision_mid_inr": str(gross_price_shortfall + charges),
        "decision_quote_event_id": decision_quote.event_id,
        "decision_quote_sha256": decision_quote.sha256(),
        "arrival_quote_event_id": arrival_quote.event_id,
        "arrival_quote_sha256": arrival_quote.sha256(),
        "fill_receipt_sha256": hashlib.sha256(json.dumps(
            fill_receipt, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest(),
        "limitations": ["PAPER_SIMULATOR_FILL_NOT_EXCHANGE_EXECUTION",
                        "MARKET_MOVEMENT_IS_DECISION_MID_TO_ARRIVAL_MID",
                        "COST_COMPONENTS_MUST_BE_PRESENT_IN_THE_RECEIPT"],
    }
    body["attribution_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return body
