from __future__ import annotations

import json
from pathlib import Path

from scripts.validate_trial_count_reconciliation import AUDIT, INDEX, LEDGER, PINS, REPORT, validate


ROOT = Path(__file__).resolve().parents[1]


def test_protected_trial_count_reconciles_to_pinned_ledger() -> None:
    assert validate() == []

    pins = json.loads(PINS.read_text(encoding="utf-8"))
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    index = json.loads(INDEX.read_text(encoding="utf-8"))
    note = "14 failed 2026Q4 trials"

    assert LEDGER.is_file()
    assert AUDIT.is_file()
    assert pins["files"]["docs/trials/ledger.jsonl"] == report["ledger"]["normalized_lf_sha256"]
    assert report["ledger"]["jsonl_record_count"] == 14
    assert report["ledger"]["record_kinds"] == {"history": 1, "trial": 13}
    assert report["ledger"]["protected_trial_verdicts"] == {"FAIL": 13}
    assert note in INDEX.read_text(encoding="utf-8")
    assert note in AUDIT.read_text(encoding="utf-8")
    fb4 = next(row for row in index["tasks"] if row["id"] == "FB-0004")
    assert note in fb4["note"]


def test_reconciliation_validator_cli_reports_verified_count(capsys) -> None:
    from scripts.validate_trial_count_reconciliation import main

    assert main() == 0
    assert "14 JSONL rows = 1 history + 13 protected FAIL trials" in capsys.readouterr().out
