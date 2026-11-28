import hashlib
import json
import sqlite3
from pathlib import Path

import duckdb
import pytest

from financial_brain.portfolio.legacy_open_trade_reconciliation import (
    LegacyOpenTradeReconciliationError,
    build_legacy_open_trade_reconciliation,
)
from financial_brain.portfolio.legacy_migration import intraday_row_events


def _trade(trade_id: str, *, strategy: str = "ORB", exit_ts=None, exit_px=None,
           mode: str = "live") -> dict:
    return {
        "trade_id": trade_id, "mode": mode, "version": "live-v1",
        "day": "2026-11-03", "strategy": strategy, "symbol": "EXAMPLE", "side": "long",
        "qty": 2, "entry_ts": "2026-11-03T10:00:00+05:30", "entry_px": 100.0,
        "exit_ts": exit_ts, "exit_px": exit_px,
    }


def _create_paper(path: Path, missing_ids: tuple[str, ...]) -> None:
    con = duckdb.connect(str(path))
    con.execute(
        """CREATE TABLE trades (
             trade_id VARCHAR, mode VARCHAR, version VARCHAR, day VARCHAR, strategy VARCHAR,
             symbol VARCHAR, side VARCHAR, qty INTEGER, entry_ts VARCHAR, entry_px DOUBLE,
             exit_ts VARCHAR, exit_px DOUBLE)"""
    )
    con.executemany(
        "INSERT INTO trades VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            tuple(_trade("closed-row", exit_ts="2026-11-03T11:00:00+05:30", exit_px=101).values()),
            tuple(_trade("replay-row", mode="replay").values()),
        ],
    )
    for trade_id in missing_ids:
        con.execute("INSERT INTO trades VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    tuple(_trade(trade_id).values()))
    con.close()


def _unresolved(trade_id: str, *, strategy: str = "ORB") -> dict:
    events = intraday_row_events(_trade(trade_id, strategy=strategy))
    return next(event.normalized() for event in events
                if event.event_kind.value == "UNRESOLVED_POSITION")


def _create_ledger(path: Path, events: list[dict], *, corrupt_hash: bool = False) -> None:
    con = sqlite3.connect(path)
    con.execute(
        """CREATE TABLE portfolio_events (
             sequence INTEGER PRIMARY KEY, account_id TEXT, event_json TEXT,
             payload_sha256 TEXT)"""
    )
    for seq, event in enumerate(events, start=1):
        encoded = json.dumps(event, sort_keys=True, separators=(",", ":"))
        digest = "0" * 64 if corrupt_hash else hashlib.sha256(encoded.encode()).hexdigest()
        con.execute(
            "INSERT INTO portfolio_events VALUES (?, ?, ?, ?)",
            (seq, event["account_id"], encoded, digest),
        )
    con.commit()
    con.close()


def test_read_only_audit_matches_source_ids_and_keeps_unreceipted_trades_unknown(tmp_path):
    paper, ledger = tmp_path / "paper.duckdb", tmp_path / "canonical.sqlite"
    _create_paper(paper, ("trade-a", "trade-b"))
    _create_ledger(ledger, [_unresolved("trade-a"), _unresolved("trade-b")])
    before = (hashlib.sha256(paper.read_bytes()).hexdigest(),
              hashlib.sha256(ledger.read_bytes()).hexdigest())

    report = build_legacy_open_trade_reconciliation(
        paper, ledger, captured_at_utc="2026-11-28T17:00:00+00:00")

    after = (hashlib.sha256(paper.read_bytes()).hexdigest(),
             hashlib.sha256(ledger.read_bytes()).hexdigest())
    assert before == after
    assert report["source_live_trade_rows"] == 3
    assert report["source_missing_exit_count"] == 2
    assert report["canonical_unresolved_count"] == 2
    assert report["source_hash_mismatch_count"] == 0
    assert report["identity_sets_match"] is True
    assert report["canonical_receipt_classifications"]["OPEN_UNKNOWN"] == 2
    assert report["pnl_release_authorized"] is False
    assert "trade-a" not in json.dumps(report)


def test_source_and_canonical_identity_mismatch_is_visible_without_leaking_ids(tmp_path):
    paper, ledger = tmp_path / "paper.duckdb", tmp_path / "canonical.sqlite"
    _create_paper(paper, ("source-only",))
    _create_ledger(ledger, [_unresolved("canonical-only")])

    report = build_legacy_open_trade_reconciliation(
        paper, ledger, captured_at_utc="2026-11-28T17:00:00+00:00")

    assert report["identity_sets_match"] is False
    assert report["source_only_count"] == 1
    assert report["canonical_only_count"] == 1
    assert report["pnl_release_authorized"] is False
    assert "source-only" not in json.dumps(report)
    assert "canonical-only" not in json.dumps(report)


def test_matching_ids_with_changed_source_row_hash_are_not_reconciled(tmp_path):
    paper, ledger = tmp_path / "paper.duckdb", tmp_path / "canonical.sqlite"
    _create_paper(paper, ("trade-a",))
    _create_ledger(ledger, [_unresolved("trade-a", strategy="changed-source-row")])

    report = build_legacy_open_trade_reconciliation(
        paper, ledger, captured_at_utc="2026-11-28T17:00:00+00:00")

    assert report["id_sets_match"] is True
    assert report["source_hash_mismatch_count"] == 1
    assert report["source_hashes_match"] is False
    assert report["identity_sets_match"] is False
    assert report["pnl_release_authorized"] is False


def test_canonical_payload_hash_mismatch_fails_closed(tmp_path):
    paper, ledger = tmp_path / "paper.duckdb", tmp_path / "canonical.sqlite"
    _create_paper(paper, ("trade-a",))
    _create_ledger(ledger, [_unresolved("trade-a")], corrupt_hash=True)

    with pytest.raises(LegacyOpenTradeReconciliationError, match="payload hash mismatch"):
        build_legacy_open_trade_reconciliation(
            paper, ledger, captured_at_utc="2026-11-28T17:00:00+00:00")
