from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal as D

import pytest

from financial_brain.forward_edge.bar_tick_audit import (
    BarTickAuditError,
    BarTickExecutionObservation,
    compare_bar_and_tick_executions,
)


def _observation(**changes) -> BarTickExecutionObservation:
    row = BarTickExecutionObservation(
        date(2025, 1, 2), "NSE:OPT-RELIANCE-25000CE", "BUY", 10, D("100"),
        8, D("100.10"), 8, D("100.10"), "a" * 64, "b" * 64,
        "SIMULATED_QUOTE", D("2"),
    )
    return replace(row, **changes)


def test_matching_fills_produce_small_cost_envelope_and_stable_report_hash() -> None:
    report = compare_bar_and_tick_executions(observations=(_observation(),))
    row = report["observations"][0]

    assert row["classification"] == "AGREES_WITHIN_TOLERANCE"
    assert row["fill_ratio_difference"] == 0
    assert row["uncertainty_cost_interval_bps"][0] == row["uncertainty_cost_interval_bps"][1]
    assert report["uncertainty_propagation"]["not_a_confidence_interval"] is True
    assert report["uncertainty_propagation"]["unfilled_quantity_price_imputed"] is False
    assert report["promotion_inference_allowed"] is False
    assert report["report_sha256"] == compare_bar_and_tick_executions(
        observations=(_observation(),))["report_sha256"]


def test_bar_fill_overstatement_is_labeled_and_cost_interval_propagates() -> None:
    report = compare_bar_and_tick_executions(
        observations=(_observation(tick_filled_quantity=4, tick_average_price=D("100.20")),))
    row = report["observations"][0]

    assert row["classification"] == "BAR_OVERSTATES_FILL"
    assert row["bar_fill_ratio"] == 0.8
    assert row["tick_fill_ratio"] == 0.4
    assert row["uncertainty_cost_interval_bps"][0] < row["uncertainty_cost_interval_bps"][1]
    assert report["summary"]["maximum_absolute_cost_difference_bps"] != "0"


def test_bar_understatement_and_price_only_discrepancy_are_distinguished() -> None:
    more_tick = compare_bar_and_tick_executions(
        observations=(_observation(bar_filled_quantity=4, tick_filled_quantity=8),))
    price_only = compare_bar_and_tick_executions(
        observations=(_observation(tick_average_price=D("100.20")),))
    assert more_tick["observations"][0]["classification"] == "BAR_UNDERSTATES_FILL"
    assert price_only["observations"][0]["classification"] == "PRICE_COST_DISCREPANCY"


def test_zero_fill_keeps_price_unknown_without_fabricated_cost() -> None:
    report = compare_bar_and_tick_executions(observations=(
        _observation(bar_filled_quantity=0, bar_average_price=None,
                     tick_filled_quantity=0, tick_average_price=None),))
    row = report["observations"][0]
    assert row["classification"] == "AGREES_WITHIN_TOLERANCE"
    assert row["bar_average_price"] is None and row["tick_average_price"] is None
    assert row["bar_execution_cost_bps_on_requested_notional"] == "0"


def test_sell_side_shortfall_uses_correct_sign_and_observed_broker_label_is_preserved() -> None:
    report = compare_bar_and_tick_executions(observations=(
        _observation(side="SELL", arrival_price=D("100"), bar_average_price=D("99.90"),
                     tick_average_price=D("99.80"), tick_evidence_class="OBSERVED_BROKER"),))
    row = report["observations"][0]
    assert D(row["bar_execution_cost_bps_on_requested_notional"]) > 0
    assert row["tick_evidence_class"] == "OBSERVED_BROKER"


@pytest.mark.parametrize("changes", [
    {"tick_filled_quantity": 11},
    {"bar_filled_quantity": 0, "bar_average_price": D("100")},
    {"tick_filled_quantity": 3, "tick_average_price": None},
    {"explicit_fee_bps": D("-1")},
    {"tick_evidence_class": "FIXTURE"},
    {"tick_source_sha256": "z" * 64},
])
def test_invalid_replay_evidence_fails_closed(changes) -> None:
    with pytest.raises(BarTickAuditError):
        compare_bar_and_tick_executions(observations=(_observation(**changes),))


def test_duplicate_instrument_session_is_rejected() -> None:
    with pytest.raises(BarTickAuditError, match="unique"):
        compare_bar_and_tick_executions(observations=(_observation(), _observation()))
