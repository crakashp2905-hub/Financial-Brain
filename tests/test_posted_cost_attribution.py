from decimal import Decimal

import pytest

from financial_brain.forward_edge.paper_accounting import rebuild_paper_accounting
from financial_brain.learning.posted_cost_attribution import (
    PostedCostAttributionError,
    attribute_posted_costs_once,
)


def evidence():
    items = [{"order_id": "o1", "brokerage": "1.00", "stt": "0.40", "exchange": "0.30",
              "sebi": "0.10", "stamp": "0.10", "gst": "0.10", "dp": "0.00",
              "impact": "0.00", "total": "2.00"},
             {"order_id": "o1", "type": "SIMULATED_ADVERSE_SELECTION", "total": "0.50"}]
    report = rebuild_paper_accounting(
        account_id="cost-attribution", capital=Decimal("10000"),
        events=[{"event_id": "q1", "instrument_id": "NSE:INFY"}],
        intents=[{"order_id": "o1", "event_id": "q1", "side": "BUY", "quantity": 2,
                  "limit_price": "100", "simulated_at": "2026-11-30T04:00:00+00:00"}],
        receipts=[{"order_id": "o1", "status": "FILLED", "filled_quantity": 2,
                   "average_price": "100", "charges_inr": "2.50", "cost_items": items,
                   "simulation_fidelity": "OBSERVED_QUOTE_SIM"}],
    )
    report["cost_line_items"][0]["cost_items"] = items
    receipt = {"order_id": "o1", "quote_provenance": {"event_sha256": "a" * 64},
               "simulator_invariants": {"status": "PASS"}, "visible_depth_fills": [["100", 2]]}
    return report, {"o1": receipt}


def test_cost_components_are_attributed_to_action_and_not_deducted_a_second_time():
    report, receipts = evidence()

    rows = attribute_posted_costs_once(
        accounting_report=report, order_to_action={"o1": "decision-1"}, receipts_by_order=receipts)

    assert len(rows) == 1
    row = rows[0]
    assert row.action_id == "decision-1"
    assert row.posted_costs_inr == Decimal("2.50")
    assert row.fee_components_inr["brokerage"] == Decimal("1.00")
    assert row.fee_components_inr["stt"] == Decimal("0.40")
    assert row.fee_components_inr["adverse_selection"] == Decimal("0.50")
    assert row.separate_reward_deduction_inr == 0
    assert "SPREAD_AND_EXECUTION_PRICE" in row.price_effects_embedded_in_equity
    assert "VISIBLE_DEPTH_PRICE_WALK_NOT_CALIBRATED_MARKET_IMPACT" in row.price_effects_embedded_in_equity
    assert row.equity_costs_applied_once is True


def test_all_fills_need_one_action_mapping_and_receipt_costs_must_reconcile():
    report, receipts = evidence()
    with pytest.raises(PostedCostAttributionError, match="every and only costed fill orders"):
        attribute_posted_costs_once(accounting_report=report, order_to_action={}, receipts_by_order=receipts)
    with pytest.raises(PostedCostAttributionError, match="receipt is missing"):
        attribute_posted_costs_once(accounting_report=report, order_to_action={"o1": "decision-1"},
                                    receipts_by_order={})
    duplicated = {**report, "cost_line_items": [*report["cost_line_items"], report["cost_line_items"][0]]}
    with pytest.raises(PostedCostAttributionError, match="one-to-one"):
        attribute_posted_costs_once(accounting_report=duplicated,
                                    order_to_action={"o1": "decision-1"}, receipts_by_order=receipts)


def test_unreconciled_or_unitemized_ledger_costs_cannot_enter_a_learning_reward():
    report, receipts = evidence()
    unreconciled = {**report, "cash_reconciled": False}
    with pytest.raises(PostedCostAttributionError, match="must be reconciled"):
        attribute_posted_costs_once(accounting_report=unreconciled,
                                    order_to_action={"o1": "decision-1"}, receipts_by_order=receipts)
    broken = {**report, "charges_inr": "9.00"}
    with pytest.raises(PostedCostAttributionError, match="do not reconcile"):
        attribute_posted_costs_once(accounting_report=broken,
                                    order_to_action={"o1": "decision-1"}, receipts_by_order=receipts)
