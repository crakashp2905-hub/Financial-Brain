from __future__ import annotations

import hashlib
from dataclasses import replace

import pytest

from financial_brain.forward_edge.desk_account_audit import (
    DeskAccountAuditError,
    DeskAccountSnapshot,
    DeskPosition,
    PendingInstruction,
    UnresolvedDeskPosition,
    build_desk_account_audit,
    snapshot_from_canonical_ledger,
)
from financial_brain.portfolio.canonical_ledger import (
    AssetClass,
    CanonicalPortfolioLedger,
    EventKind,
    PortfolioEvent,
)


SHA = hashlib.sha256(b"frozen fixture source").hexdigest()


def _snapshot(*, desk="equity", account="paper-equity", settled=(('INF0001', "12.5"),), pending=()):
    return DeskAccountSnapshot(
        desk_id=desk, account_id=account, as_of="2026-12-01", currency="INR",
        period_start="2026-11-01",
        cash="400", nav="1000", opening_nav="950", external_flows="0",
        cash_receivables="0",
        settled_units=settled,
        positions=(DeskPosition("pos-1", "NSE:INFY", "EQUITY", "6", "100", "1", "600", "600",
                                "CASH_ASSET_MARK_TO_MARKET",
                                "ledger:pos-1", SHA),),
        pending_instructions=pending, source_ref="ledger:paper-equity", source_sha256=SHA,
        unresolved_positions=(),
    )


def test_desk_audit_reconciles_net_return_positions_units_pending_and_hash():
    report = build_desk_account_audit(report_id="daily-2026-12-01", snapshots=(
        _snapshot(pending=(PendingInstruction("order-1", "OPEN", "oms:order-1", SHA),)),))
    row = report["desks"][0]
    assert report["completeness"] == "COMPLETE"
    assert row["cash_inr"] == "400"
    assert row["nav_inr"] == "1000"
    assert row["net_pnl_inr"] == "50"
    assert row["net_return"] == "0.05263157894736842105263157895"
    assert row["settled_units"] == {"INF0001": "12.5"}
    assert row["pending_instructions"][0]["instruction_id"] == "order-1"
    assert len(report["report_sha256"]) == 64


def test_unknown_pending_and_settled_sources_are_gaps_not_zero():
    report = build_desk_account_audit(report_id="daily", snapshots=(
        _snapshot(settled=None, pending=None),))
    assert report["completeness"] == "INCOMPLETE"
    assert report["desks"][0]["settled_units"] is None
    assert report["desks"][0]["pending_instructions"] is None
    assert {row["gap"] for row in report["gaps"]} == {
        "SETTLED_UNIT_SOURCE_MISSING", "PENDING_INSTRUCTION_SOURCE_MISSING"}


def test_zero_units_and_empty_pending_are_explicit_complete_values():
    report = build_desk_account_audit(report_id="daily", snapshots=(
        _snapshot(settled=(), pending=()),))
    assert report["completeness"] == "COMPLETE"
    assert report["desks"][0]["settled_units"] == {}
    assert report["desks"][0]["pending_instructions"] == []


def test_futures_notional_is_exposure_not_nav_contribution():
    future = DeskPosition("nifty-future", "NFO:NIFTY-FUT", "FUTURE", 2, 20000, 25,
                          1000000, "-5000", "FUTURES_VARIATION_MARGIN", "ledger:future", SHA)
    snapshot = _snapshot(settled=(), pending=())
    snapshot = replace(snapshot, cash="10000", nav="5000", opening_nav="4900",
                       positions=(future,))
    row = build_desk_account_audit(report_id="futures", snapshots=(snapshot,))["desks"][0]
    assert row["nav_inr"] == "5000"
    assert row["positions"][0]["exposure_inr"] == "1000000"
    assert row["positions"][0]["nav_contribution_inr"] == "-5000"


def test_unresolved_legacy_positions_are_visible_and_block_completeness():
    unresolved = UnresolvedDeskPosition("legacy-1", "NSE:UNKNOWN", "EQUITY", 10,
                                        "import:legacy-1", SHA)
    report = build_desk_account_audit(report_id="daily", snapshots=(
        replace(_snapshot(pending=()), unresolved_positions=(unresolved,)),))
    assert report["completeness"] == "INCOMPLETE"
    assert report["desks"][0]["unresolved_positions"][0]["instrument_id"] == "NSE:UNKNOWN"
    assert report["gaps"] == [{"desk_id": "equity", "gap": "UNRESOLVED_LEGACY_POSITIONS"}]


def test_return_period_must_precede_asof():
    snapshot = replace(_snapshot(pending=()), period_start="2026-12-01")
    with pytest.raises(DeskAccountAuditError, match="precede"):
        build_desk_account_audit(report_id="daily", snapshots=(snapshot,))


def test_canonical_ledger_adapter_projects_cash_equity_nav_and_source_hash(tmp_path):
    ledger = CanonicalPortfolioLedger(tmp_path / "desk.sqlite")
    at = "2026-12-01T09:00:00+05:30"

    def event(event_id, kind, **values):
        return PortfolioEvent("paper-equity", "equity", "fixture", event_id, SHA, kind, at,
                             **values)

    ledger.import_events([
        event("cash", EventKind.CASH_FLOW, cash_delta="10000"),
        event("buy", EventKind.FILL, asset_class=AssetClass.EQUITY, instrument_id="NSE:INFY",
              side="BUY", quantity="10", price="100"),
        event("mark", EventKind.MARK, asset_class=AssetClass.EQUITY, instrument_id="NSE:INFY",
              price="110"),
    ])
    snapshot = snapshot_from_canonical_ledger(
        ledger=ledger, desk_id="equity", account_id="paper-equity",
        as_of="2026-12-01T15:30:00+05:30", period_start="2026-11-30",
        opening_nav="10000", external_flows="0", settled_units=(), pending_instructions=(),
    )
    report = build_desk_account_audit(report_id="ledger-cut", snapshots=(snapshot,))
    row = report["desks"][0]
    assert row["cash_inr"] == "9000"
    assert row["nav_inr"] == "10100"
    assert row["positions"][0]["exposure_inr"] == "1100"
    assert row["source_sha256"] == snapshot.source_sha256


def test_canonical_ledger_adapter_keeps_futures_notional_out_of_nav(tmp_path):
    ledger = CanonicalPortfolioLedger(tmp_path / "futures.sqlite")
    at = "2026-12-01T09:00:00+05:30"

    def event(event_id, kind, **values):
        return PortfolioEvent("paper-futures", "futures", "fixture", event_id, SHA, kind, at,
                             **values)

    ledger.import_events([
        event("cash", EventKind.CASH_FLOW, cash_delta="10000"),
        event("buy", EventKind.FILL, asset_class=AssetClass.FUTURE, instrument_id="NFO:NIFTY-FUT",
              side="BUY", quantity="2", price="20000", multiplier="25"),
        event("mark", EventKind.MARK, asset_class=AssetClass.FUTURE, instrument_id="NFO:NIFTY-FUT",
              price="20100"),
    ])
    snapshot = snapshot_from_canonical_ledger(
        ledger=ledger, desk_id="futures", account_id="paper-futures",
        as_of="2026-12-01T15:30:00+05:30", period_start="2026-11-30",
        opening_nav="10000", external_flows="0", settled_units=(), pending_instructions=(),
    )
    row = build_desk_account_audit(report_id="futures-cut", snapshots=(snapshot,))["desks"][0]
    assert row["nav_inr"] == "15000"
    assert row["positions"][0]["exposure_inr"] == "1005000"
    assert row["positions"][0]["nav_contribution_inr"] == "5000"


def test_canonical_ledger_adapter_rejects_unconverted_foreign_cash(tmp_path):
    ledger = CanonicalPortfolioLedger(tmp_path / "foreign-cash.sqlite")
    ledger.append(PortfolioEvent(
        account_id="paper-us", sleeve_id="us", source_system="fixture", source_event_id="cash-us",
        source_sha256=SHA, event_kind=EventKind.CASH_FLOW, occurred_at="2026-12-01T09:00:00+05:30",
        currency="USD", cash_delta="100",
    ))
    with pytest.raises(DeskAccountAuditError, match="non-INR cash"):
        snapshot_from_canonical_ledger(
            ledger=ledger, desk_id="us-equity", account_id="paper-us",
            as_of="2026-12-01T15:30:00+05:30", period_start="2026-11-30",
            opening_nav="10000", external_flows="0", settled_units=(), pending_instructions=(),
        )


def test_canonical_ledger_adapter_preserves_unresolved_legacy_row(tmp_path):
    ledger = CanonicalPortfolioLedger(tmp_path / "unresolved.sqlite")
    at = "2026-12-01T09:00:00+05:30"
    ledger.import_events([
        PortfolioEvent("paper-equity", "equity", "fixture", "cash", SHA,
                       EventKind.CASH_FLOW, at, cash_delta="10000"),
        PortfolioEvent("paper-equity", "equity", "legacy-import", "legacy-position", SHA,
                       EventKind.UNRESOLVED_POSITION, at, asset_class=AssetClass.EQUITY,
                       instrument_id="NSE:UNKNOWN", quantity="10"),
    ])
    snapshot = snapshot_from_canonical_ledger(
        ledger=ledger, desk_id="equity", account_id="paper-equity",
        as_of="2026-12-01T15:30:00+05:30", period_start="2026-11-30",
        opening_nav="10000", external_flows="0", settled_units=(), pending_instructions=(),
    )
    report = build_desk_account_audit(report_id="legacy-import", snapshots=(snapshot,))
    assert report["completeness"] == "INCOMPLETE"
    assert report["desks"][0]["unresolved_positions"][0]["unresolved_id"] == "legacy-position"


def test_audit_fails_closed_on_nav_mismatch_and_duplicate_account():
    bad = _snapshot()
    with pytest.raises(DeskAccountAuditError, match="reconcile"):
        build_desk_account_audit(report_id="daily", snapshots=(
            replace(bad, nav="1001"),))
    with pytest.raises(DeskAccountAuditError, match="unique"):
        build_desk_account_audit(report_id="daily", snapshots=(bad, _snapshot(desk="options")))


def test_audit_requires_same_asof_and_valid_source_hashes():
    first = _snapshot(pending=())
    later = replace(first, desk_id="futures", account_id="paper-futures", as_of="2026-12-02")
    with pytest.raises(DeskAccountAuditError, match="as-of"):
        build_desk_account_audit(report_id="daily", snapshots=(first, later))
    invalid = DeskPosition("pos", "NSE:INFY", "EQUITY", 1, 10, 1, 10, 10,
                           "CASH_ASSET_MARK_TO_MARKET", "fixture", "bad")
    with pytest.raises(DeskAccountAuditError, match="SHA-256"):
        invalid.normalized()
