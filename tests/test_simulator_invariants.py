from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from financial_brain.forward_edge.simulator_invariants import (
    SimulatorInvariantError,
    validate_simulated_receipt,
)


NOW = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)


def evidence(*, quantity_unit="SHARES", expiry=None, latency_ms=50, filled=2,
             cash=Decimal("1000"), position=0, charges=None, cost_schedule=False,
             quote_at=None, simulated_at=None):
    quote_at = quote_at or NOW + timedelta(milliseconds=100)
    simulated_at = simulated_at or NOW + timedelta(milliseconds=150)
    request = {
        "order_id": "o1", "event_id": "q1", "quantity": 2, "side": "BUY",
        "quantity_unit": quantity_unit, "instrument_rulebook_sha256": "a" * 64,
        "earliest_fill_time": (NOW + timedelta(milliseconds=50)).isoformat(),
        "latency_ms": latency_ms, "simulated_at": simulated_at.isoformat(),
    }
    receipt = {
        "order_id": "o1", "quote_event_id": "q1", "quantity_unit": quantity_unit,
        "filled_quantity": filled, "average_price": "100" if filled else None,
        "simulated_at": simulated_at.isoformat(),
        "instrument_rulebook_sha256": "a" * 64,
        "effective_instrument_rule": {"status": "ACTIVE", "expiry": expiry},
        "quote_provenance": {"event_id": "q1", "available_at_utc": quote_at.isoformat()},
    }
    if charges is not None:
        receipt["charges_inr"] = str(charges)
        receipt["cost_items"] = [{"total": str(charges)}]
    return request, receipt, cash, position, cost_schedule


def check(args):
    request, receipt, cash, position, cost_schedule = args
    return validate_simulated_receipt(
        request=request, receipt=receipt, cash_before_inr=cash, position_before=position,
        session_date=date(2026, 11, 30), cost_schedule_configured=cost_schedule,
    )


def test_receipt_labels_gross_only_and_zero_latency_assumptions_explicitly():
    args = evidence(latency_ms=0, charges=None, cost_schedule=False)
    result = check(args)
    assert result["status"] == "PASS"
    assert result["cost_scope"] == "GROSS_ONLY"
    assert result["latency_fidelity"] == "UNMODELED_ZERO_LATENCY"
    assert result["brokerage_execution_observed"] is False


def test_costed_fill_requires_itemized_nonzero_schedule_costs():
    with pytest.raises(SimulatorInvariantError, match="zero-cost fill"):
        check(evidence(charges="0", cost_schedule=True))
    assert check(evidence(charges="1.25", cost_schedule=True))["cost_scope"] == "ITEMIZED_COSTED_SIMULATION"


def test_no_unapproved_negative_cash_or_inventory_shortfall_can_be_created():
    with pytest.raises(SimulatorInvariantError, match="negative cash without approved margin"):
        check(evidence(cash=Decimal("100"), charges="1"))
    request, receipt, cash, _position, costed = evidence(quantity_unit="SHARES", filled=2)
    request["side"] = "SELL"
    with pytest.raises(SimulatorInvariantError, match="exceeds observed long inventory"):
        validate_simulated_receipt(request=request, receipt=receipt, cash_before_inr=cash,
                                   position_before=1, session_date=date(2026, 11, 30),
                                   cost_schedule_configured=costed)


def test_derivative_receipt_requires_a_real_expiry_and_quote_before_fill():
    with pytest.raises(SimulatorInvariantError, match="unexpired listed contract"):
        check(evidence(quantity_unit="OPTION_CONTRACTS"))
    assert check(evidence(quantity_unit="OPTION_CONTRACTS", expiry="2026-11-30"))["status"] == "PASS"
    with pytest.raises(SimulatorInvariantError, match="precedes an eligible"):
        check(evidence(quote_at=NOW + timedelta(milliseconds=200),
                       simulated_at=NOW + timedelta(milliseconds=150)))
