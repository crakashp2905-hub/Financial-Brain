from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.forward_edge.market_events import EventKind, MarketEvent
from financial_brain.forward_edge.transaction_cost_attribution import (
    TransactionCostAttributionError,
    attribute_transaction_costs,
)


DECISION_AT = datetime(2026, 11, 30, 5, 0, tzinfo=timezone.utc)


def _quote(event_id, at, bid, ask, *, depth):
    return MarketEvent(event_id, EventKind.QUOTE, "NSE", "NSE:ABC", at, at, at,
                       {"bid": bid, "ask": ask, "bid_quantity": 10, "ask_quantity": 10,
                        "volume": 100, "depth": depth}, "kite:observed",
                       evidence_id=(event_id[0].lower() * 64))


def _evidence():
    decision = _quote("decision", DECISION_AT - timedelta(seconds=1), 99, 101,
                      depth={"buy": [[99, 10]], "sell": [[101, 10]]})
    arrival = _quote("arrival", DECISION_AT + timedelta(milliseconds=100), 100, 102,
                     depth={"buy": [[100, 10]], "sell": [[102, 1], [103, 1]]})
    receipt = {
        "order_id": "order-1", "side": "BUY", "filled_quantity": 2,
        "average_price": "103", "simulated_at": (DECISION_AT + timedelta(milliseconds=200)).isoformat(),
        "quote_provenance": {"event_id": arrival.event_id, "event_sha256": arrival.sha256(),
                             "evidence_id": arrival.evidence_id},
        "cost_items": [{"total": "1.55", "brokerage": "1", "stt": "0.2",
                        "exchange": "0.1", "sebi": "0.1", "stamp": "0.05",
                        "gst": "0.1", "dp": "0", "impact": "0"}],
        "charges_inr": "1.55",
    }
    return decision, arrival, receipt


def test_fill_shortfall_reconciles_all_price_and_fee_components():
    decision, arrival, receipt = _evidence()
    report = attribute_transaction_costs(decision_quote=decision, arrival_quote=arrival,
                                         decision_at=DECISION_AT, fill_receipt=receipt)
    price = report["price_effects_inr"]
    assert price == {
        "quoted_spread": "2", "market_movement": "2",
        "displayed_depth_impact": "1.0", "simulator_slippage": "1.0",
        "gross_price_shortfall_vs_decision_mid": "6", "bridge_reconciles": True,
    }
    assert report["fees_inr"] == {
        "brokerage": "1", "stt": "0.2", "exchange": "0.1", "sebi": "0.1",
        "stamp": "0.05", "gst": "0.1", "dp": "0", "scheduled_impact": "0",
        "simulated_adverse_selection": "0", "total": "1.55",
    }
    assert report["total_cost_vs_decision_mid_inr"] == "7.55"
    assert report["decision_quote_sha256"] == decision.sha256()
    assert report["arrival_quote_sha256"] == arrival.sha256()
    assert len(report["attribution_sha256"]) == 64


@pytest.mark.parametrize("mutate, message", [
    (lambda d, a, r: (d, a, r | {"charges_inr": "1.56"}), "reconcile"),
    (lambda d, a, r: (d, a, r | {"quote_provenance": {"event_id": "wrong"}}), "exact event evidence"),
    (lambda d, a, r: (d, a, {k: v for k, v in r.items() if k != "cost_items"}), "itemized fee evidence"),
    (lambda d, a, r: (d, a, r | {"filled_quantity": 3}), "does not cover"),
    (lambda d, a, r: (d, a, r | {"simulated_at": (DECISION_AT - timedelta(seconds=1)).isoformat()}), "clock is invalid"),
])
def test_missing_or_inconsistent_evidence_fails_closed(mutate, message):
    decision, arrival, receipt = _evidence()
    decision, arrival, receipt = mutate(decision, arrival, deepcopy(receipt))
    with pytest.raises(TransactionCostAttributionError, match=message):
        attribute_transaction_costs(decision_quote=decision, arrival_quote=arrival,
                                    decision_at=DECISION_AT, fill_receipt=receipt)


def test_instrument_or_venue_mismatch_is_rejected():
    decision, arrival, receipt = _evidence()
    other = MarketEvent("other", EventKind.QUOTE, "BSE", "BSE:ABC", arrival.event_time,
                        arrival.received_at, arrival.available_at, dict(arrival.payload),
                        arrival.source, evidence_id="e" * 64)
    receipt["quote_provenance"] = {"event_id": other.event_id, "event_sha256": other.sha256(),
                                  "evidence_id": other.evidence_id}
    with pytest.raises(TransactionCostAttributionError, match="same instrument and venue"):
        attribute_transaction_costs(decision_quote=decision, arrival_quote=other,
                                    decision_at=DECISION_AT, fill_receipt=receipt)
