import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.forward_edge.market_events import EventKind, MarketEvent
from financial_brain.learning.event_stream import (
    LearningEvent,
    LearningEventError,
    LearningEventKind,
    LearningEventStream,
)


NOW = datetime(2026, 11, 29, 10, tzinfo=timezone.utc)


def market_event(event_id: str, kind: EventKind, payload: dict, *, offset: int = 0) -> MarketEvent:
    received = NOW + timedelta(seconds=offset)
    return MarketEvent(event_id, kind, "NSE", "NSE:INFY", received, received, received,
                       payload, "kite", evidence_id=f"source-{event_id}")


def custom_event(event_id: str, kind: LearningEventKind, *, offset: int = 0) -> LearningEvent:
    at = NOW + timedelta(seconds=offset)
    return LearningEvent(event_id, kind, "NSE:INFY", at, at, "paper-ledger", "a" * 64,
                         {"value_inr": 10})


@pytest.mark.parametrize(("market_kind", "payload", "expected"), [
    (EventKind.QUOTE, {"bid": 99.9, "ask": 100.1}, LearningEventKind.QUOTE),
    (EventKind.BAR, {"open": 100, "high": 102, "low": 99, "close": 101, "volume": 10,
                     "complete": True}, LearningEventKind.BAR_CLOSE),
    (EventKind.BAR, {"open": 100, "high": 102, "low": 99, "close": 101, "volume": 10,
                     "complete": False}, LearningEventKind.BAR_UPDATE),
    (EventKind.TICK, {"price": 100, "quantity": 10}, LearningEventKind.TRADE),
    (EventKind.BROKER_UPDATE, {"order_id": "o1", "state": "PARTIAL"}, LearningEventKind.FILL),
    (EventKind.BROKER_UPDATE, {"order_id": "o1", "state": "CANCELLED"}, LearningEventKind.CANCEL),
    (EventKind.BROKER_UPDATE, {"order_id": "o1", "state": "REJECTED"}, LearningEventKind.REJECTION),
    (EventKind.HALT, {"status": "HALTED"}, LearningEventKind.HALT),
    (EventKind.CORPORATE_ACTION, {"action": "SPLIT", "ratio": [2, 1]},
     LearningEventKind.CORPORATE_ACTION),
])
def test_market_events_normalize_to_sequential_learner_event_kinds(market_kind, payload, expected):
    event = LearningEvent.from_market_event(market_event("market-1", market_kind, payload))
    assert event.kind is expected
    assert event.source_sha256 == market_event("market-1", market_kind, payload).sha256()


@pytest.mark.parametrize("kind", [LearningEventKind.CASH_FLOW, LearningEventKind.MODEL_UPDATE])
def test_cash_flow_and_model_updates_have_explicit_learner_event_kinds(kind):
    assert custom_event(kind.value, kind).kind is kind


def test_event_stream_is_append_only_idempotent_and_ordered_by_availability_not_event_time(tmp_path):
    path = tmp_path / "events.sqlite3"
    stream = LearningEventStream(path)
    first = custom_event("event-1", LearningEventKind.QUOTE, offset=0)
    delayed_old_source_event = LearningEvent(
        "event-2", LearningEventKind.TRADE, "NSE:INFY", NOW - timedelta(minutes=5),
        NOW + timedelta(seconds=1), "kite", "b" * 64, {"price": 99},
    )
    assert stream.append(first)
    assert not stream.append(first)
    assert stream.append(delayed_old_source_event)
    assert stream.verify()["integrity"] == "VALID"
    with pytest.raises(LearningEventError, match="conflicting event content"):
        stream.append(custom_event("event-1", LearningEventKind.CANCEL))
    with pytest.raises(LearningEventError, match="availability order"):
        stream.append(custom_event("event-3", LearningEventKind.FILL, offset=-1))
    stream.close()
    resumed = LearningEventStream(path)
    assert [row["event_id"] for row in resumed.records()] == ["event-1", "event-2"]
    resumed.close()


def test_event_stream_audit_detects_direct_database_tampering(tmp_path):
    path = tmp_path / "events.sqlite3"
    stream = LearningEventStream(path)
    stream.append(custom_event("event-1", LearningEventKind.CASH_FLOW))
    stream.close()
    with sqlite3.connect(path) as con:
        con.execute("DROP TRIGGER learning_events_no_update")
        con.execute("UPDATE learning_events SET event_json=replace(event_json,'value_inr','rewritten')")
    with pytest.raises(LearningEventError, match="corrupt"):
        LearningEventStream(path)


def test_learning_event_rejects_bad_hash_and_keeps_source_and_availability_clocks_separate():
    with pytest.raises(LearningEventError, match="SHA-256"):
        LearningEvent("e", LearningEventKind.QUOTE, "NSE:INFY", NOW, NOW, "kite", "bad", {})
    event = LearningEvent("clock-skew", LearningEventKind.QUOTE, "NSE:INFY",
                          NOW + timedelta(seconds=2), NOW, "kite", "c" * 64, {})
    assert event.available_at_utc < event.event_time_utc
