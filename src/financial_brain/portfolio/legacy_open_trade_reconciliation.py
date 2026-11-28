"""Read-only reconciliation of legacy intraday rows missing exit evidence."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb

from .legacy_exit_adjudication import LegacyExitStatus, classify_legacy_exits
from .legacy_migration import intraday_row_events

ACCOUNT = "intraday:live-v1:live"


class LegacyOpenTradeReconciliationError(ValueError):
    """The source snapshot or canonical ledger cannot support a safe comparison."""


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _id_set_sha256(values: set[str]) -> str:
    return hashlib.sha256("\n".join(sorted(values)).encode("utf-8")).hexdigest()


def build_legacy_open_trade_reconciliation(
    paper_db: Path | str,
    canonical_ledger: Path | str,
    *,
    captured_at_utc: str,
) -> dict[str, Any]:
    """Compare open legacy trade identities with unresolved canonical positions.

    Both databases are opened read-only. The result contains aggregate counts and
    hashes of the compared ID sets, never the underlying trade or broker IDs.
    """
    paper_path = Path(paper_db).resolve()
    ledger_path = Path(canonical_ledger).resolve()
    for path in (paper_path, ledger_path):
        if not path.is_file():
            raise FileNotFoundError(f"required local snapshot is unavailable: {path}")
    try:
        captured = datetime.fromisoformat(captured_at_utc.replace("Z", "+00:00"))
    except ValueError as exc:
        raise LegacyOpenTradeReconciliationError("capture time must be ISO-8601") from exc
    if captured.tzinfo is None:
        raise LegacyOpenTradeReconciliationError("capture time must include a timezone")

    source = duckdb.connect(str(paper_path), read_only=True)
    try:
        tables = {row[0] for row in source.execute("SHOW TABLES").fetchall()}
        if "trades" not in tables:
            raise LegacyOpenTradeReconciliationError("paper source has no trades table")
        column_names = {row[0] for row in source.execute('DESCRIBE "trades"').fetchall()}
        required = {"trade_id", "mode", "day", "exit_ts", "exit_px"}
        if not required <= column_names:
            raise LegacyOpenTradeReconciliationError("paper trades table is missing required exit fields")
        totals = source.execute(
            """SELECT count(*), count(*) FILTER (WHERE exit_ts IS NULL OR exit_px IS NULL),
                      min(day), max(day)
                 FROM trades WHERE mode = 'live'"""
        ).fetchone()
        if totals is None:
            raise LegacyOpenTradeReconciliationError("paper source trade summary is unavailable")
        source_rows, _missing_exit_rows, period_start, period_end = totals
        column_order = [row[0] for row in source.execute('DESCRIBE "trades"').fetchall()]
        # Select the full rows so their source-bound row hashes can be compared
        # with the canonical unresolved events, without returning row data.
        missing_rows = source.execute(
            """SELECT * FROM trades
               WHERE mode = 'live' AND (exit_ts IS NULL OR exit_px IS NULL)"""
        ).fetchall()
        source_hashes: dict[str, str] = {}
        for values in missing_rows:
            row = dict(zip(column_order, values))
            trade_id = row.get("trade_id")
            if not isinstance(trade_id, str) or not trade_id.strip():
                raise LegacyOpenTradeReconciliationError(
                    "missing-exit source rows require non-empty trade IDs")
            if trade_id in source_hashes:
                raise LegacyOpenTradeReconciliationError(
                    "missing-exit source trade IDs are not unique")
            unresolved_events = [
                event.normalized() for event in intraday_row_events(row)
                if event.event_kind.value == "UNRESOLVED_POSITION"
            ]
            if len(unresolved_events) != 1:
                raise LegacyOpenTradeReconciliationError(
                    "missing-exit source row did not produce one unresolved event")
            source_hashes[trade_id] = str(unresolved_events[0]["source_sha256"])
        source_ids = list(source_hashes)
    finally:
        source.close()

    if any(not isinstance(value, str) or not value.strip() for value in source_ids):
        raise LegacyOpenTradeReconciliationError("missing-exit source rows require non-empty trade IDs")
    source_id_set = set(source_ids)
    if len(source_id_set) != len(source_ids):
        raise LegacyOpenTradeReconciliationError("missing-exit source trade IDs are not unique")

    ledger_uri = ledger_path.as_uri() + "?mode=ro"
    with sqlite3.connect(ledger_uri, uri=True) as con:
        con.row_factory = sqlite3.Row
        try:
            records = con.execute(
                """SELECT event_json, payload_sha256 FROM portfolio_events
                   WHERE account_id = ? ORDER BY sequence""",
                (ACCOUNT,),
            ).fetchall()
        except sqlite3.Error as exc:
            raise LegacyOpenTradeReconciliationError("canonical ledger schema is unavailable") from exc

    events: list[dict[str, object]] = []
    for record in records:
        encoded = str(record["event_json"])
        if hashlib.sha256(encoded.encode("utf-8")).hexdigest() != record["payload_sha256"]:
            raise LegacyOpenTradeReconciliationError("canonical payload hash mismatch")
        event = json.loads(encoded)
        if isinstance(event, dict):
            events.append(event)
    canonical_unresolved = [
        event for event in events if event.get("event_kind") == "UNRESOLVED_POSITION"
        and event.get("account_id") == ACCOUNT
    ]
    canonical_hashes: dict[str, str] = {}
    for event in canonical_unresolved:
        metadata = event.get("metadata")
        if not isinstance(metadata, dict):
            raise LegacyOpenTradeReconciliationError("canonical unresolved event metadata is unavailable")
        trade_id = metadata.get("legacy_trade_id")
        source_hash = event.get("source_sha256")
        if not isinstance(trade_id, str) or not trade_id.strip():
            raise LegacyOpenTradeReconciliationError("canonical unresolved trade ID is unavailable")
        if not isinstance(source_hash, str) or not source_hash.strip():
            raise LegacyOpenTradeReconciliationError("canonical unresolved source hash is unavailable")
        if trade_id in canonical_hashes:
            raise LegacyOpenTradeReconciliationError("canonical unresolved trade IDs are duplicated")
        canonical_hashes[trade_id] = source_hash
    canonical_ids = list(canonical_hashes)
    canonical_id_set = set(canonical_ids)

    cases = classify_legacy_exits(events)
    counts = {
        status.value: sum(case.classification is status for case in cases)
        for status in LegacyExitStatus
    }
    source_only = source_id_set - canonical_id_set
    canonical_only = canonical_id_set - source_id_set
    common_ids = source_id_set & canonical_id_set
    source_hash_mismatch_count = sum(
        source_hashes[trade_id] != canonical_hashes[trade_id] for trade_id in common_ids
    )
    id_sets_match = not source_only and not canonical_only
    return {
        "schema": "fb.legacy-open-trade-reconciliation.v1",
        "captured_at_utc": captured.isoformat(),
        "source_database_sha256": _file_sha256(paper_path),
        "canonical_database_sha256": _file_sha256(ledger_path),
        "source_live_trade_rows": int(source_rows),
        "source_period": {"first_day": period_start, "last_day": period_end},
        "source_missing_exit_count": len(source_id_set),
        "canonical_unresolved_count": len(canonical_id_set),
        "source_missing_exit_ids_sha256": _id_set_sha256(source_id_set),
        "canonical_unresolved_ids_sha256": _id_set_sha256(canonical_id_set),
        "id_sets_match": id_sets_match,
        "source_hash_mismatch_count": source_hash_mismatch_count,
        "source_hashes_match": id_sets_match and source_hash_mismatch_count == 0,
        "identity_sets_match": id_sets_match and source_hash_mismatch_count == 0,
        "source_only_count": len(source_only),
        "canonical_only_count": len(canonical_only),
        "canonical_receipt_classifications": counts,
        "pnl_release_authorized": (
            id_sets_match and source_hash_mismatch_count == 0
            and counts[LegacyExitStatus.OPEN_UNKNOWN.value] == 0
            and counts[LegacyExitStatus.LEDGER_INCOMPLETE.value] == 0
        ),
        "policy": "Only exact source-bound broker receipts classify a close; this read-only audit never invents an exit fill.",
    }


__all__ = ["LegacyOpenTradeReconciliationError", "build_legacy_open_trade_reconciliation"]
