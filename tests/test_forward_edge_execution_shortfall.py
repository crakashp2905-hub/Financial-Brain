from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from financial_brain.forward_edge.execution_shortfall import (
    ExecutionShortfallError,
    ExecutionShortfallInput,
    report_execution_shortfall,
    report_quote_evidenced_shortfall,
)
from financial_brain.forward_edge.execution import ExecResult, Quote, OrderIntent, marketable_limit
from financial_brain.forward_edge.market_events import EventKind, MarketEvent


T0 = datetime(2026, 11, 26, 4, tzinfo=timezone.utc)


def _input(**overrides):
    values = dict(
        side="BUY", order_quantity=10, filled_quantity=7,
        decision_bid=D("99"), decision_ask=D("101"),
        arrival_bid=D("100"), arrival_ask=D("102"),
        observed_paper_fill=D("102.5"), model_expected_fill=D("102.25"),
        decision_quote_status="OBSERVED", arrival_quote_status="OBSERVED",
        paper_fill_model_id="paper-fill-v3",
        decision_at=T0, arrival_at=T0 + timedelta(seconds=2),
        fill_at=T0 + timedelta(seconds=3),
    )
    values.update(overrides)
    return ExecutionShortfallInput(**values)


def _quote_event(event_id, available_at, *, bid, ask, event_time=None):
    return MarketEvent(
        event_id=event_id, kind=EventKind.QUOTE, venue="NSE", instrument_id="NSE:INFY",
        event_time=event_time or available_at, received_at=available_at,
        available_at=available_at,
        payload={"bid": float(bid), "ask": float(ask),
                 "bid_quantity": 100, "ask_quantity": 100},
        source="kite", evidence_id=f"evidence-{event_id}")


def test_shortfall_bridge_reconciles_and_labels_the_fill_model_hypothetical():
    report = report_execution_shortfall(_input())
    bp = report["shortfall_bp_of_decision_mid"]
    assert bp["decision_mid_to_fill"] == pytest.approx(
        bp["decision_mid_to_touch"] + bp["decision_touch_to_arrival_touch"]
        + bp["arrival_touch_to_observed_fill"])
    assert report["bridge_reconciles"] is True
    assert report["reference_evidence"]["paper_fill_model"] == "HYPOTHETICAL_MODEL_REFERENCE"
    assert report["hypothetical_references"] == ["PAPER_FILL_MODEL"]
    assert report["filled_quantity"] == 7


def test_sell_sign_and_unknown_quote_provenance_are_disclosed():
    report = report_execution_shortfall(_input(
        side="SELL", decision_quote_status="UNKNOWN", arrival_quote_status="HYPOTHETICAL"))
    assert report["shortfall_bp_of_decision_mid"]["decision_mid_to_touch"] > 0
    assert report["unknown_references"] == ["DECISION_QUOTE"]
    assert report["hypothetical_references"] == ["ARRIVAL_QUOTE", "PAPER_FILL_MODEL"]


def test_invalid_fill_quantity_or_timestamp_order_is_refused():
    with pytest.raises(ExecutionShortfallError, match="filled quantity"):
        report_execution_shortfall(_input(filled_quantity=11))
    with pytest.raises(ExecutionShortfallError, match="causally ordered"):
        report_execution_shortfall(_input(arrival_at=T0 - timedelta(seconds=1)))


def test_evidenced_shortfall_uses_predecision_quote_and_first_eligible_arrival_quote():
    decision = _quote_event("decision", T0 - timedelta(milliseconds=100),
                            bid="99", ask="101", event_time=T0 - timedelta(milliseconds=200))
    too_early = _quote_event("too-early", T0 + timedelta(milliseconds=1900),
                             bid="100", ask="102")
    arrival = _quote_event("arrival", T0 + timedelta(seconds=2), bid="104", ask="106")
    later = _quote_event("later", T0 + timedelta(milliseconds=2300), bid="110", ask="112")
    intent = OrderIntent("NSE:INFY", "BUY", 10, T0, D("0.05"))
    fill = marketable_limit(intent, [
        Quote(arrival.available_at, D(str(arrival.payload["bid"])), D(str(arrival.payload["ask"])),
              100, 100, "kite", "NSE", arrival.event_id, arrival.evidence_id),
        Quote(later.available_at, D(str(later.payload["bid"])), D(str(later.payload["ask"])),
              100, 100, "kite", "NSE", later.event_id, later.evidence_id),
    ], timedelta(seconds=2))
    report = report_quote_evidenced_shortfall(
        side="BUY", order_quantity=10, decision_at=T0, decision_quote=decision,
        arrival_quote_candidates=(later, too_early, arrival), fill_result=fill,
        fill_at=T0 + timedelta(seconds=3), model_expected_fill=D("106.1"),
        paper_fill_model_id="quote-sim-v1", modeled_latency=timedelta(seconds=2),
        maximum_quote_age=timedelta(seconds=2))
    assert report["decision_mid"] == "100.0"  # no later quote becomes the decision benchmark
    assert report["arrival_quote_event_id"] == "arrival"
    assert report["candidate_set_completeness"] == "NOT_INFERRED"
    assert report["bridge_reconciles"] is True
    assert len(report["decision_quote_sha256"]) == len(report["arrival_quote_sha256"]) == 64
    assert len(report["evidence_sha256"]) == 64


def test_evidenced_shortfall_rejects_future_decision_quote_and_wrong_fill_quote():
    future = _quote_event("future-decision", T0 + timedelta(seconds=1), bid="99", ask="101")
    with pytest.raises(ExecutionShortfallError, match="not legally observable"):
        report_quote_evidenced_shortfall(
            side="BUY", order_quantity=1, decision_at=T0, decision_quote=future,
            arrival_quote_candidates=(), fill_result=ExecResult("FILLED", 1, D("101"), "AT_TOUCH"),
            fill_at=T0 + timedelta(seconds=2),
            model_expected_fill=D("101"), paper_fill_model_id="v1",
            modeled_latency=timedelta(0), maximum_quote_age=timedelta(seconds=2))

    decision = _quote_event("decision", T0 - timedelta(milliseconds=100), bid="99", ask="101")
    selected = _quote_event("arrival", T0 + timedelta(seconds=1), bid="100", ask="102")
    fill = marketable_limit(OrderIntent("NSE:INFY", "BUY", 1, T0, D("0.05")),
                            [Quote(selected.available_at, D(str(selected.payload["bid"])),
                                   D(str(selected.payload["ask"])), 100, 100,
                                   "kite", "NSE", selected.event_id, selected.evidence_id)],
                            timedelta(seconds=1))
    other = _quote_event("wrong", T0 + timedelta(seconds=1), bid="100", ask="102")
    with pytest.raises(ExecutionShortfallError, match="does not match"):
        report_quote_evidenced_shortfall(
            side="BUY", order_quantity=1, decision_at=T0, decision_quote=decision,
            arrival_quote_candidates=(other,), fill_result=fill,
            fill_at=T0 + timedelta(seconds=2), model_expected_fill=D("102"),
            paper_fill_model_id="v1", modeled_latency=timedelta(seconds=1),
            maximum_quote_age=timedelta(seconds=2))
