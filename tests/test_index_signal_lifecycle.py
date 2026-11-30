from datetime import datetime, timedelta, timezone
from dataclasses import asdict
import hashlib
import json

import pytest

from financial_brain.forward_edge.index_signal_lifecycle import reconcile_index_signal_evidence
from financial_brain.forward_edge.market_events import EventKind, MarketEvent

NOW = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc)
FORECAST = "forecast-123"
ISSUE_SHA = "a" * 64
MODEL_SHA = "b" * 64
INSTRUMENT = "NFO:NIFTY26DEC26000CE"


def issue(**changes):
    value = {
        "forecast_id": FORECAST, "session_date": "2026-11-25", "status": "ISSUED",
        "model_sha256": MODEL_SHA,
        "paper_eligible": True, "paper_eligibility_reason": None,
        "max_quote_age_ms": 5000,
        "option_quote_snapshot": {"status": "OBSERVED", "instrument_id": INSTRUMENT,
                                  "source_id": "KITE_CONNECT", "observation_tier": "LIVE_OBSERVED"},
    }
    return value | changes


def quote(*, bid=100, ask=110, depth=100, event_id="option-mark", available_at=NOW):
    return MarketEvent(
        event_id=event_id, kind=EventKind.QUOTE, venue="NFO", instrument_id=INSTRUMENT,
        event_time=available_at - timedelta(milliseconds=10), received_at=available_at,
        available_at=available_at, source="KITE_CONNECT",
        payload={"bid": bid, "ask": ask, "bid_quantity": depth, "ask_quantity": depth,
                 "volume": 1000, "depth": {"buy": [[bid, depth]], "sell": [[ask, depth]]}},
    )


def records(*, entry_fill=50, exit_fill=0, mark=None):
    decision = {"decision_id": "entry-decision", "outcome": "TRADE", "payload": {
        "forecast_id": FORECAST, "forecast_payload_sha256": ISSUE_SHA,
        "forecast_model_sha256": MODEL_SHA,
        "option_exit_policy": {"position_id": "entry-decision"},
    }}
    intents = [{"order_id": "entry-order", "decision_id": "entry-decision",
                "instrument_id": INSTRUMENT, "side": "BUY", "quantity": 50,
                "quantity_unit": "OPTION_CONTRACTS"}]
    receipts = [{"order_id": "entry-order", "status": "FILLED", "filled_quantity": entry_fill,
                 "requested_quantity": 50, "side": "BUY", "quantity_unit": "OPTION_CONTRACTS"}]
    positions = {INSTRUMENT: entry_fill}
    states = {"entry-order": "FILLED"}
    decisions = [decision]
    if exit_fill:
        decisions.append({"decision_id": "exit-decision", "outcome": "CLOSE_POSITION", "payload": {
            "adapter": "index-option-position-v1", "position_id": "entry-decision"}})
        intents.append({"order_id": "exit-order", "decision_id": "exit-decision",
                        "instrument_id": INSTRUMENT, "side": "SELL", "quantity": 50,
                        "quantity_unit": "OPTION_CONTRACTS"})
        receipts.append({"order_id": "exit-order", "status": "FILLED", "filled_quantity": exit_fill,
                         "requested_quantity": 50, "side": "SELL", "quantity_unit": "OPTION_CONTRACTS"})
        positions[INSTRUMENT] = max(0, entry_fill - exit_fill)
        states["exit-order"] = "FILLED"
    return {"decisions": decisions, "intents": intents, "execution_receipts": receipts,
            "accounting": {"positions": positions, "oms_order_states": states},
            "events": [mark.as_dict()] if mark else []}


def reconcile(*, forecast=None, session_records=None, at=NOW):
    return reconcile_index_signal_evidence(
        issue=forecast or issue(), issue_sha256=ISSUE_SHA, records=session_records or {},
        evaluated_at=at, exchange_date="2026-11-25", mode="LIVE_PAPER",
    )


def test_eligible_forecast_without_route_decision_is_paper_eligible():
    result = reconcile()
    assert result.state == "PAPER_ELIGIBLE"
    assert result.decision_id is None
    evidence = asdict(result)
    digest = evidence.pop("evidence_sha256")
    assert hashlib.sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":"),
                                 allow_nan=False).encode()).hexdigest() == digest


def test_forecast_id_with_wrong_payload_or_model_hash_is_not_treated_as_unrouted():
    tampered = records()
    tampered["decisions"][0]["payload"]["forecast_model_sha256"] = "c" * 64
    result = reconcile(session_records=tampered)
    assert result.state == "UNPRICED"
    assert result.reason == "DECISION_FORECAST_HASH_OR_MODEL_BINDING_MISMATCH"


@pytest.mark.parametrize(("forecast", "mode", "expected"), [
    (issue(), "RESEARCH", "RESEARCH_ONLY"),
    (issue(status="ABSTAINED", paper_eligible=False), "LIVE_PAPER", "NO_TRADE"),
    (issue(paper_eligible=False, paper_eligibility_reason="NO_LIQUID_CONTRACT"),
     "LIVE_PAPER", "WATCH"),
])
def test_nonrouted_forecast_states_are_classified_without_inventing_trade(forecast, mode, expected):
    result = reconcile_index_signal_evidence(issue=forecast, issue_sha256=ISSUE_SHA,
                                              records={}, evaluated_at=NOW,
                                              exchange_date="2026-11-25", mode=mode)
    assert result.state == expected
    assert result.mark_bid is None


def test_zero_fill_is_unfilled_and_open_position_uses_executable_bid_without_pnl():
    no_fill = records(entry_fill=0)
    no_fill["execution_receipts"][0]["status"] = "CANCELED"
    assert reconcile(session_records=no_fill).state == "UNFILLED"

    open_result = reconcile(session_records=records(mark=quote(bid=100, ask=110)))
    assert open_result.state == "OPEN"
    assert open_result.mark_bid == "100"
    assert open_result.mark_event_id == "option-mark"
    assert not hasattr(open_result, "unrealized_pnl")


@pytest.mark.parametrize("mark", [
    None,
    quote(available_at=NOW - timedelta(seconds=10)),
    quote(depth=10),
])
def test_open_position_is_unpriced_without_fresh_exitable_bid_depth(mark):
    result = reconcile(session_records=records(mark=mark))
    assert result.state == "UNPRICED"
    assert result.mark_bid is None
    assert result.remaining_quantity == 50


def test_partial_exit_and_closed_statuses_follow_filled_receipts_only():
    partial = reconcile(session_records=records(exit_fill=20, mark=quote()))
    assert (partial.state, partial.entry_filled_quantity, partial.exit_filled_quantity,
            partial.remaining_quantity) == ("PARTIALLY_EXITED", 50, 20, 30)

    closed_records = records(exit_fill=50)
    closed_records["accounting"]["positions"] = {}
    closed = reconcile(session_records=closed_records)
    assert (closed.state, closed.remaining_quantity, closed.mark_bid) == ("CLOSED", 0, None)
