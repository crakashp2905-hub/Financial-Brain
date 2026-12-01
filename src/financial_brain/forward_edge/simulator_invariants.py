"""Fail-closed consistency checks applied to simulated paper execution receipts."""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any


class SimulatorInvariantError(ValueError):
    """A simulated execution violates a portfolio, contract, cost or time invariant."""


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def validate_simulated_receipt(*, request: dict[str, Any], receipt: dict[str, Any],
                               cash_before_inr: Decimal, position_before: int,
                               session_date: date, cost_schedule_configured: bool) -> dict[str, Any]:
    """Validate and label one simulated fill before it is persisted.

    Costless gross-only evidence and zero-latency assumptions remain available for
    research, but the receipt explicitly records those limitations. They are not
    promoted to validated execution facts.
    """
    try:
        requested = int(request["quantity"])
        filled = int(receipt["filled_quantity"])
        price = Decimal(str(receipt["average_price"])) if filled else Decimal(0)
        charges = Decimal(str(receipt.get("charges_inr", "0")))
        simulated_at = datetime.fromisoformat(str(receipt["simulated_at"]))
        eligible_at = datetime.fromisoformat(str(request["earliest_fill_time"]))
        quote_at = datetime.fromisoformat(str(receipt["quote_provenance"]["available_at_utc"]))
        session_day = date.fromisoformat(str(request.get("exchange_date", session_date.isoformat())))
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise SimulatorInvariantError(f"receipt lacks valid invariant inputs: {exc}") from exc
    if (requested < 1 or filled < 0 or filled > requested or charges < 0
            or not charges.is_finite() or not price.is_finite() or (filled and price <= 0)):
        raise SimulatorInvariantError("receipt quantity, price or cost violates financial bounds")
    if receipt.get("order_id") != request.get("order_id"):
        raise SimulatorInvariantError("receipt order identity differs from its durable intent")
    if receipt.get("quote_event_id") != request.get("event_id"):
        raise SimulatorInvariantError("receipt quote identity differs from its durable intent")
    if receipt.get("instrument_rulebook_sha256") != request.get("instrument_rulebook_sha256"):
        raise SimulatorInvariantError("receipt does not attest the intent's effective instrument rulebook")
    effective_rule = receipt.get("effective_instrument_rule")
    if not isinstance(effective_rule, dict) or effective_rule.get("status") != "ACTIVE":
        raise SimulatorInvariantError("fill requires an active effective instrument rule")
    if receipt.get("quantity_unit") in {"OPTION_CONTRACTS", "FUTURES_CONTRACTS"}:
        expiry = effective_rule.get("expiry")
        if not isinstance(expiry, str) or date.fromisoformat(expiry) < session_day:
            raise SimulatorInvariantError("derivative fill requires a verified, unexpired listed contract")
    if filled:
        if receipt.get("quote_event_id") != receipt.get("quote_provenance", {}).get("event_id"):
            raise SimulatorInvariantError("fill quote identity differs from its immutable quote provenance")
        if quote_at < eligible_at or simulated_at < eligible_at or simulated_at < quote_at:
            raise SimulatorInvariantError("simulated fill precedes an eligible, available quote")
    if type(position_before) is not int or position_before < 0:
        raise SimulatorInvariantError("cash-paper inventory must be a non-negative whole-unit position")
    if request.get("side") == "BUY" and receipt.get("quantity_unit") != "FUTURES_CONTRACTS":
        notional = price * filled
        post_cash = cash_before_inr - notional - charges
        if post_cash < 0:
            raise SimulatorInvariantError("simulated fill would create negative cash without approved margin")
    if request.get("side") == "SELL" and filled > position_before:
        raise SimulatorInvariantError("simulated sell exceeds observed long inventory")
    cost_items = receipt.get("cost_items")
    if cost_schedule_configured and filled:
        if not isinstance(cost_items, list) or not cost_items or charges <= 0:
            raise SimulatorInvariantError("configured cost schedule cannot produce a zero-cost fill")
        itemized = sum((Decimal(str(row["total"])) for row in cost_items), Decimal(0))
        if itemized != charges:
            raise SimulatorInvariantError("itemized simulated costs do not reconcile to receipt charges")
        cost_scope = "ITEMIZED_COSTED_SIMULATION"
    else:
        cost_scope = "GROSS_ONLY"
    latency_ms = request.get("latency_ms")
    if type(latency_ms) is not int or latency_ms < 0:
        raise SimulatorInvariantError("modeled latency must be a non-negative integer")
    return {
        "status": "PASS",
        "invariants": ["quantity_bounds", "effective_instrument_rule", "quote_precedes_fill",
                       "cash_or_inventory", "cost_scope_explicit"],
        "cost_scope": cost_scope,
        "latency_fidelity": "UNMODELED_ZERO_LATENCY" if latency_ms == 0 else "CONFIGURED_LATENCY",
        "brokerage_execution_observed": False,
        "simulated_at": simulated_at.isoformat(),
    }
