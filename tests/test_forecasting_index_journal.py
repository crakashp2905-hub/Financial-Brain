import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from financial_brain.forecasting.index_journal import (
    ForecastIssue,
    ForecastJournalError,
    append_issue,
    connect,
    expected_session_intervals,
    missing_intervals,
)

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 11, 25)
END = datetime(2026, 11, 25, 9, 30, tzinfo=IST)


def issue(**changes):
    fields = {"session_date": DAY, "interval_end": END,
              "decision_at": END + timedelta(seconds=5),
              "issued_at": END + timedelta(seconds=6),
              "model_sha256": "a" * 64, "feature_manifest_sha256": "b" * 64,
              "index_id": "NIFTY_50", "bar_cutoff_at": END,
              "data_source_at": END, "strategy_config_sha256": "c" * 64,
              "option_quote_snapshot": {"status": "UNAVAILABLE", "reason": "no quote"},
              "expected_cost_bps": 12.5, "paper_eligible": False,
              "paper_eligibility_reason": "missing_executable_option_quote",
              "status": "ISSUED", "probabilities": {"UP": .6, "DOWN": .2, "FLAT": .2},
              "source_observed_at": END, "source_available_at": END + timedelta(seconds=5),
              "max_quote_age_ms": 1000, "abstention_or_miss_reason": None}
    resolved = fields | changes
    resolved["bar_cutoff_at"] = changes.get("bar_cutoff_at", resolved["interval_end"])
    return ForecastIssue(**resolved)


def test_issue_ledger_is_idempotent_and_exposes_missing_intervals(tmp_path):
    con = connect(tmp_path / "journal.sqlite")
    try:
        first = append_issue(con, issue())
        second = append_issue(con, issue())
        assert first["idempotent_retry"] is False
        assert second["idempotent_retry"] is True
        assert len(first["payload_sha256"]) == 64
        expected = (END, END + timedelta(minutes=15))
        assert missing_intervals(con, DAY, expected) == [expected[1].isoformat()]
        assert len(expected_session_intervals(DAY)) == 25
    finally:
        con.close()


def test_journal_rejects_stale_issued_data_and_conflicting_replays(tmp_path):
    con = connect(tmp_path / "journal.sqlite")
    try:
        with pytest.raises(ForecastJournalError, match="stale quote"):
            append_issue(con, issue(source_available_at=END + timedelta(seconds=5),
                                    decision_at=END + timedelta(seconds=10),
                                    issued_at=END + timedelta(seconds=11), max_quote_age_ms=100))
        append_issue(con, issue())
        with pytest.raises(ForecastJournalError, match="conflicting replay"):
            append_issue(con, issue(status="ABSTAINED", abstention_or_miss_reason="uncertain"))
    finally:
        con.close()


def test_missed_and_abstained_intervals_are_explicit_and_append_only(tmp_path):
    con = connect(tmp_path / "journal.sqlite")
    try:
        miss = issue(status="MISSED", probabilities=None, source_observed_at=None,
                     source_available_at=None, abstention_or_miss_reason="feed outage")
        append_issue(con, miss)
        next_end = END + timedelta(minutes=15)
        abstain = issue(interval_end=next_end, decision_at=next_end + timedelta(seconds=5),
                        issued_at=next_end + timedelta(seconds=6),
                        source_observed_at=next_end, source_available_at=next_end + timedelta(seconds=5),
                        status="ABSTAINED", abstention_or_miss_reason="low confidence")
        append_issue(con, abstain)
        rows = con.execute("SELECT status, probabilities_json FROM forecast_issues ORDER BY status").fetchall()
        assert rows[0]["status"] == "ABSTAINED"
        assert rows[1]["status"] == "MISSED" and rows[1]["probabilities_json"] is None
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            con.execute("DELETE FROM forecast_issues")
    finally:
        con.close()


def test_event_persists_complete_forecast_and_option_decision_evidence(tmp_path):
    con = connect(tmp_path / "journal.sqlite")
    try:
        row = issue(option_quote_snapshot={
            "status": "OBSERVED", "source_snapshot_sha256": "d" * 64,
            "observed_at": END.isoformat(),
            "available_at": (END + timedelta(seconds=5)).isoformat(),
            "bid": 99.0, "ask": 101.0, "bid_depth": 10, "ask_depth": 12,
        }, paper_eligible=True, paper_eligibility_reason=None)
        receipt = append_issue(con, row)
        stored = con.execute("SELECT * FROM forecast_issues").fetchone()
        assert stored["issue_id"] == receipt["issue_id"]
        assert stored["forecast_id"] == receipt["forecast_id"] == stored["issue_id"]
        assert stored["index_id"] == "NIFTY_50"
        assert stored["bar_cutoff_at"] == END.isoformat()
        assert stored["data_source_at"] == END.isoformat()
        assert stored["strategy_config_sha256"] == "c" * 64
        assert '"status":"OBSERVED"' in stored["option_quote_snapshot_json"]
        assert stored["expected_cost_bps"] == 12.5
        assert stored["paper_eligible"] == 1
        assert stored["paper_eligibility_reason"] is None
    finally:
        con.close()


def test_paper_eligible_event_requires_observed_quote_and_no_refusal_reason():
    with pytest.raises(ForecastJournalError, match="observed option quote"):
        issue(paper_eligible=True, paper_eligibility_reason=None).normalized()
    with pytest.raises(ForecastJournalError, match="cannot carry a refusal reason"):
        issue(option_quote_snapshot={
            "status": "OBSERVED", "source_snapshot_sha256": "d" * 64,
            "observed_at": END.isoformat(),
            "available_at": (END + timedelta(seconds=5)).isoformat(),
            "bid": 99.0, "ask": 101.0, "bid_depth": 1, "ask_depth": 1,
        }, paper_eligible=True,
            paper_eligibility_reason="blocked").normalized()


def test_schema_migration_preserves_old_forecasts_as_unknown_and_ineligible(tmp_path):
    path = tmp_path / "legacy.sqlite"
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE forecast_issues (
        issue_id TEXT PRIMARY KEY, session_date TEXT NOT NULL, interval_end TEXT NOT NULL,
        decision_at TEXT NOT NULL, issued_at TEXT NOT NULL, model_sha256 TEXT NOT NULL,
        feature_manifest_sha256 TEXT NOT NULL, status TEXT NOT NULL,
        probabilities_json TEXT, source_observed_at TEXT, source_available_at TEXT,
        quote_age_ms INTEGER, max_quote_age_ms INTEGER NOT NULL,
        abstention_or_miss_reason TEXT, payload_sha256 TEXT NOT NULL)""")
    con.execute("INSERT INTO forecast_issues VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        "legacy", DAY.isoformat(), END.isoformat(), END.isoformat(), END.isoformat(),
        "a" * 64, "b" * 64, "MISSED", None, None, None, None, 1000, "old miss", "e" * 64))
    con.commit()
    con.close()

    migrated = connect(path)
    try:
        row = migrated.execute("SELECT * FROM forecast_issues WHERE issue_id='legacy'").fetchone()
        assert row["index_id"] == "UNKNOWN_LEGACY"
        assert row["option_quote_snapshot_json"] == '{"status":"UNKNOWN_LEGACY"}'
        assert row["expected_cost_bps"] is None
        assert row["paper_eligible"] == 0
        assert row["paper_eligibility_reason"] == "legacy_record_missing_decision_evidence"
        assert row["forecast_id"] is None
    finally:
        migrated.close()


def test_forecast_identity_includes_index_and_config_and_rejects_future_source_clock():
    base = issue()
    other_index = issue(index_id="BANK_NIFTY")
    other_config = issue(strategy_config_sha256="f" * 64)
    assert base.normalized()["forecast_id"] != other_index.normalized()["forecast_id"]
    assert base.normalized()["forecast_id"] != other_config.normalized()["forecast_id"]
    with pytest.raises(ForecastJournalError, match="cannot follow the forecast bar cutoff"):
        issue(data_source_at=END + timedelta(seconds=1)).normalized()


def test_bad_or_stale_option_quote_cannot_be_marked_paper_eligible():
    quote = {"status": "OBSERVED", "source_snapshot_sha256": "d" * 64,
             "observed_at": END.isoformat(), "available_at": END.isoformat(),
             "bid": 100.0, "ask": 99.0, "bid_depth": 2, "ask_depth": 2}
    with pytest.raises(ForecastJournalError, match="quote values and depth"):
        issue(option_quote_snapshot=quote, paper_eligible=True,
              paper_eligibility_reason=None).normalized()

    stale = quote | {"ask": 101.0,
                     "available_at": (END + timedelta(seconds=3)).isoformat()}
    with pytest.raises(ForecastJournalError, match="stale option quote"):
        issue(option_quote_snapshot=stale, paper_eligible=True,
              paper_eligibility_reason=None).normalized()
