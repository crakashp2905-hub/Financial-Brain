from __future__ import annotations

import pytest

from financial_brain.execution.oms import model as oms
from financial_brain.execution.oms.journal import Journal
from financial_brain.learning.order_state import (
    LearningOrderState,
    OrderStateError,
    read_learning_order_updates,
    to_learning_events,
)
from financial_brain.learning.event_stream import LearningEventStream


def test_learning_order_states_replay_durably_from_oms_wal_after_restart(tmp_path):
    path = tmp_path / "oms.duckdb"
    order = oms.Order("client-1", "strategy", "2026-11-27", "INFY", "NSE", "BUY",
                      10, 100.0)
    journal = Journal(path)
    journal.record(order, "CREATE")
    order = oms.advance(order, oms.APPROVED)
    journal.record(order, "APPROVED")
    order = oms.advance(order, oms.SUBMITTED)
    journal.record(order, "SUBMIT")
    order = oms.advance(order, oms.OPEN, broker_id="broker-1")
    journal.record(order, "ACK")
    order = oms.advance(order, oms.PARTIAL, filled_qty=4, avg_price=100.1)
    journal.record(order, "PARTIAL")
    order = oms.advance(order, oms.FILLED, filled_qty=10, avg_price=100.2)
    journal.record(order, "FILL")
    journal.close()

    recovered = Journal(path)
    try:
        updates = read_learning_order_updates(recovered, "client-1")
        assert [update.state for update in updates] == [
            LearningOrderState.NEW, LearningOrderState.NEW, LearningOrderState.UNKNOWN,
            LearningOrderState.ACK, LearningOrderState.PARTIAL, LearningOrderState.FILLED,
        ]
        assert updates[-2].filled_quantity == 4
        assert updates[-1].filled_quantity == updates[-1].order_quantity == 10
        assert recovered.verify()["ok"] is True
        stream_path = tmp_path / "learning.sqlite3"
        stream = LearningEventStream(stream_path)
        try:
            for event in to_learning_events(updates):
                assert stream.append(event)
            assert stream.verify()["events"] == len(updates)
        finally:
            stream.close()
        reopened_stream = LearningEventStream(stream_path)
        try:
            records = reopened_stream.records()
            assert [row["payload"]["order_state"] for row in records] == [
                "NEW", "NEW", "UNKNOWN", "ACK", "PARTIAL", "FILLED"]
            assert reopened_stream.verify()["integrity"] == "VALID"
        finally:
            reopened_stream.close()
    finally:
        recovered.close()


def test_learning_order_state_refuses_corrupt_oms_chain(tmp_path):
    journal = Journal(tmp_path / "oms.duckdb")
    order = oms.Order("client-2", "strategy", "2026-11-27", "INFY", "NSE", "BUY", 10, 100.0)
    journal.record(order, "CREATE")
    journal.con.execute("UPDATE oms_events SET payload='{}' WHERE seq=1")
    try:
        with pytest.raises(OrderStateError, match="hash chain is invalid"):
            read_learning_order_updates(journal, "client-2")
    finally:
        journal.close()


def test_learning_order_state_checks_scope_and_returns_empty_for_unknown_id(tmp_path):
    journal = Journal(tmp_path / "oms.duckdb")
    order = oms.Order("client-3", "strategy", "2026-11-27", "INFY", "NSE", "BUY", 10, 100.0)
    journal.record(order, "CREATE")
    try:
        assert read_learning_order_updates(journal, "missing") == ()
        with pytest.raises(OrderStateError, match="client ID"):
            read_learning_order_updates(journal, " ")
    finally:
        journal.close()
