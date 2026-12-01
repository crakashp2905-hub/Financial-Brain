from __future__ import annotations

import hashlib
import json

import pytest

from financial_brain.research.failure_memory import FailureMemory
from financial_brain.research.historical_postmortems import (
    HistoricalPostmortemError,
    import_failed_trial_ledger,
)


def test_import_preserves_failed_ledger_rows_as_summary_only_without_penalties(tmp_path):
    source = tmp_path / "ledger.jsonl"
    records = [
        {"date": "2026-10-13", "recorded_at": "2026-10-13T03:53:19Z",
         "name": "M1 cost-aware momentum book", "prereg": "M1 prereg",
         "failed": ["G3"], "verdict": "FAIL", "mean_a": -0.01},
        {"date": "2026-10-14", "name": "B4 index mean reversion and VWAP",
         "failed": ["G3", "G4"], "rules": {"vwap_bounce": {"t": -0.5}}, "verdict": "FAIL"},
        {"date": "2026-10-14", "name": "passing control", "failed": [], "verdict": "PASS"},
    ]
    source.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in records), encoding="utf-8")
    database = tmp_path / "failures.sqlite"
    result = import_failed_trial_ledger(source, database)
    assert result["failed_rows"] == 2
    assert result["created"] == 2
    assert result["repeat_penalty_eligible"] == 0
    with FailureMemory(database) as memory:
        assert memory.audit()
        rows = memory._con.execute("SELECT body_json FROM failures ORDER BY sequence").fetchall()
        stored = [json.loads(row[0]) for row in rows]
        assert all(row["evidence_quality"] == "SUMMARY_ONLY" for row in stored)
        assert all(row["usable_for_repeat_penalty"] is False for row in stored)
        assert all(row["source_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest() for row in stored)
        assert {row["family"] for row in stored} == {
            "historical-trial:M1 cost-aware momentum book",
            "historical-trial:B4 index mean reversion and VWAP",
        }
        assert all(memory.penalty(row["variant_sha256"]) == 1.0 for row in stored)


def test_import_is_atomic_and_idempotent_for_unchanged_source(tmp_path):
    source = tmp_path / "ledger.jsonl"
    source.write_text(json.dumps({"date": "2026-10-13", "name": "trial", "failed": ["G3"],
                                  "verdict": "FAIL"}) + "\n", encoding="utf-8")
    database = tmp_path / "failures.sqlite"
    first = import_failed_trial_ledger(source, database)
    repeated = import_failed_trial_ledger(source, database)
    assert first["created"] == 1
    assert repeated["created"] == 0
    assert repeated["idempotent_retries"] == 1
    with FailureMemory(database) as memory:
        assert len(memory._con.execute("SELECT * FROM failures").fetchall()) == 1
        assert memory.audit()


@pytest.mark.parametrize("text", ["{not-json}\n", "[]\n", "{\"verdict\":\"FAIL\"}\n"])
def test_malformed_failure_row_is_rejected(tmp_path, text):
    source = tmp_path / "ledger.jsonl"
    source.write_text(text, encoding="utf-8")
    with pytest.raises(HistoricalPostmortemError):
        import_failed_trial_ledger(source, tmp_path / "failures.sqlite")
