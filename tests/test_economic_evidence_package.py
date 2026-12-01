from __future__ import annotations

import pytest

from financial_brain.forward_edge.economic_evidence_package import (
    EconomicEvidencePackageError,
    build_economic_evidence_payload,
    export_economic_evidence_package,
)
from financial_brain.forward_edge.evidence_bundle import verify_evidence_bundle


HASH = "a" * 64


def records():
    return {
        "equity_series": [
            {"session_date": "2026-01-01", "opening_equity_inr": 10_000,
             "closing_equity_inr": 10_100, "gross_pnl_inr": 110,
             "total_costs_inr": 10, "net_pnl_inr": 100,
             "external_flows_inr": 0, "source_sha256": HASH},
            {"session_date": "2026-01-02", "opening_equity_inr": 10_100,
             "closing_equity_inr": 10_075, "gross_pnl_inr": -20,
             "total_costs_inr": 5, "net_pnl_inr": -25,
             "external_flows_inr": 0, "source_sha256": HASH},
        ],
        "fee_lines": [
            {"fee_line_id": "fee-1", "session_date": "2026-01-01",
             "cost_category": "BROKERAGE", "amount_inr": 10, "source_sha256": HASH},
            {"fee_line_id": "fee-2", "session_date": "2026-01-02",
             "cost_category": "TAX_AND_EXCHANGE", "amount_inr": 5, "source_sha256": HASH},
        ],
        "trades": [
            {"trade_id": "trade-1", "outcome": "FILLED",
             "decision_at_utc": "2026-01-01T09:30:00Z",
             "fill_at_utc": "2026-01-01T09:30:01Z", "source_sha256": HASH},
            {"trade_id": "trade-2", "outcome": "UNKNOWN",
             "decision_at_utc": "2026-01-02T09:30:00+05:30", "source_sha256": HASH},
        ],
        "rejected_opportunities": [
            {"opportunity_id": "opp-1", "decision_at_utc": "2026-01-01T09:29:00Z",
             "reason": "COST_GATE", "source_sha256": HASH},
        ],
        "open_marks": [
            {"mark_id": "mark-1", "position_id": "position-1",
             "marked_at_utc": "2026-01-02T15:30:00+05:30",
             "source_available_at_utc": "2026-01-02T15:29:59+05:30",
             "mark_price": 123.45, "source_sha256": HASH},
        ],
        "data_source_access": [
            {"access_id": "access-1", "source_id": "KITE", "dataset": "NSE_QUOTES",
             "accessed_at_utc": "2026-01-01T09:20:00+05:30", "usage": "PAPER_REPLAY",
             "permission_reference": "account-rights-record-1",
             "permission_source_sha256": HASH,
             "effective_from_utc": "2025-01-01T00:00:00Z",
             "effective_until_utc": None, "source_sha256": HASH},
        ],
    }


def test_payload_includes_every_required_dataset_and_is_deterministic():
    first, manifest = build_economic_evidence_payload(records())
    second, second_manifest = build_economic_evidence_payload(records())
    assert first == second
    assert manifest == second_manifest
    assert manifest["schema"] == "fb.economic-evidence-package.v1"
    assert {entry["dataset"] for entry in manifest["datasets"]} == set(records())
    assert b'"outcome":"UNKNOWN"' in first["data/trades.jsonl"]
    assert b"2026-01-02T15:29:59+05:30" in first["data/open_marks.jsonl"]


def test_exported_bundle_hash_verifies_and_manifest_lists_exact_rows(tmp_path):
    output = tmp_path / "economic-evidence.zip"
    report = export_economic_evidence_package(
        records=records(), output=output,
        reproduction_command=("python", "-m", "pytest", "tests/test_economic_evidence_package.py", "-q"),
    )
    verified = verify_evidence_bundle(output)
    assert report.bundle.bundle_sha256 == verified.bundle_sha256
    assert len(report.package_manifest_sha256) == 64
    assert report.dataset_counts == {
        "equity_series": 2, "fee_lines": 2, "trades": 2,
        "rejected_opportunities": 1, "open_marks": 1, "data_source_access": 1,
    }


def test_daily_equity_and_itemized_costs_must_reconcile():
    broken = records()
    broken["equity_series"][0]["closing_equity_inr"] = 10_099
    with pytest.raises(EconomicEvidencePackageError, match="equity movement"):
        build_economic_evidence_payload(broken)

    broken = records()
    broken["fee_lines"][0]["amount_inr"] = 9
    with pytest.raises(EconomicEvidencePackageError, match="itemized fee lines"):
        build_economic_evidence_payload(broken)


def test_every_required_dataset_must_be_explicit_even_when_empty():
    broken = records()
    del broken["rejected_opportunities"]
    with pytest.raises(EconomicEvidencePackageError, match="exactly these datasets"):
        build_economic_evidence_payload(broken)


def test_untraceable_dates_or_permission_evidence_are_rejected():
    broken = records()
    broken["open_marks"][0]["source_available_at_utc"] = "2026-01-02T09:30:00"
    with pytest.raises(EconomicEvidencePackageError, match="timezone"):
        build_economic_evidence_payload(broken)

    broken = records()
    broken["data_source_access"][0]["permission_source_sha256"] = "missing"
    with pytest.raises(EconomicEvidencePackageError, match="permission_source_sha256"):
        build_economic_evidence_payload(broken)
