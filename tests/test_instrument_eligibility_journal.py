from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.forward_edge.eligibility_journal import (
    EligibilityJournal,
    EligibilityJournalError,
    InstrumentEligibilityRecord,
    record_from_data_gate,
)
from financial_brain.forward_edge.data_gate import DataGateResult, GateReason


NOW = datetime(2026, 11, 29, 10, tzinfo=timezone.utc)
INPUT_HASH = "a" * 64


def record(record_id="nifty-1", instrument="NSE:ABC", *, eligible=False,
           reasons=("QUOTE_STALE",), decided_at=NOW):
    return InstrumentEligibilityRecord(
        record_id, "session-1", "strategy-v1", instrument,
        decided_at - timedelta(seconds=2), decided_at - timedelta(seconds=1), decided_at,
        eligible, reasons, INPUT_HASH, {"market_phase": "CONTINUOUS"},
    )


def test_journal_persists_records_and_idempotently_retries(tmp_path):
    path = tmp_path / "eligibility.sqlite"
    journal = EligibilityJournal(path)
    item = record()
    assert journal.append(item) is True
    assert journal.append(item) is False
    journal.close()

    reopened = EligibilityJournal(path)
    rows = reopened.records_asof(session_id="session-1", strategy_id="strategy-v1", as_of=NOW)
    assert len(rows) == 1
    assert rows[0]["record_id"] == "nifty-1"
    assert rows[0]["reason_codes"] == ["QUOTE_STALE"]
    reopened.close()


def test_record_id_cannot_be_reused_for_different_instrument_or_reason(tmp_path):
    journal = EligibilityJournal(tmp_path / "eligibility.sqlite")
    journal.append(record())
    with pytest.raises(EligibilityJournalError, match="conflicting content"):
        journal.append(record(instrument="NSE:OTHER"))
    journal.close()


def test_asof_history_preserves_all_decisions_and_latest_instrument_state(tmp_path):
    journal = EligibilityJournal(tmp_path / "eligibility.sqlite")
    first = record("one", "NSE:ABC", decided_at=NOW)
    later = record("two", "NSE:ABC", eligible=True, reasons=(), decided_at=NOW + timedelta(minutes=1))
    future = record("three", "NSE:XYZ", eligible=True, reasons=(), decided_at=NOW + timedelta(minutes=2))
    for item in (first, later, future):
        journal.append(item)

    earlier = journal.records_asof(session_id="session-1", strategy_id="strategy-v1", as_of=NOW)
    latest = journal.latest_by_instrument(
        session_id="session-1", strategy_id="strategy-v1", as_of=NOW + timedelta(minutes=1))
    assert [row["record_id"] for row in earlier] == ["one"]
    assert set(latest) == {"NSE:ABC"}
    assert latest["NSE:ABC"]["record_id"] == "two"
    journal.close()


def test_summary_keeps_each_exclusion_reason_for_no_trade_opportunities(tmp_path):
    journal = EligibilityJournal(tmp_path / "eligibility.sqlite")
    journal.append(record("a", "NSE:ABC", reasons=("QUOTE_STALE", "SPREAD_TOO_WIDE")))
    journal.append(record("b", "NSE:XYZ", reasons=("QUOTE_STALE",)))
    journal.append(record("c", "NSE:QWE", eligible=True, reasons=()))
    summary = journal.summary(session_id="session-1", strategy_id="strategy-v1", as_of=NOW)
    assert summary["observations"] == 3
    assert summary["eligible_count"] == 1
    assert summary["excluded_count"] == 2
    assert summary["exclusion_reason_counts"] == {"QUOTE_STALE": 2, "SPREAD_TOO_WIDE": 1}
    assert len(summary["record_hashes"]) == 3
    journal.close()


def test_existing_market_data_gate_maps_into_instrument_eligibility_record():
    mapped = record_from_data_gate(
        record_id="mapped", session_id="session-1", strategy_id="strategy-v1",
        instrument_id="NSE:ABC", observed_at=NOW - timedelta(seconds=2),
        available_at=NOW - timedelta(seconds=1), decided_at=NOW,
        gate=DataGateResult("NO_TRADE", (GateReason.QUOTE_STALE, GateReason.SPREAD_TOO_WIDE)),
        input_sha256=INPUT_HASH, payload={"bid": 99.0, "ask": 101.0},
    )
    assert mapped.eligible is False
    assert mapped.reason_codes == ("QUOTE_STALE", "SPREAD_TOO_WIDE")
    assert mapped.payload["bid"] == 99.0


@pytest.mark.parametrize("changes", [
    {"eligible": False, "reason_codes": ()},
    {"eligible": True, "reason_codes": ("RISK_REJECTED",)},
    {"available_at": NOW + timedelta(seconds=1)},
    {"decided_at": datetime(2026, 11, 29, 10)},
    {"input_sha256": "bad"},
])
def test_invalid_eligibility_evidence_fails_closed(changes):
    with pytest.raises(EligibilityJournalError):
        replace(record(), **changes)


def test_payload_must_be_json_and_finite():
    with pytest.raises(EligibilityJournalError, match="finite canonical JSON"):
        replace(record(), payload={"bad": float("nan")})
