from __future__ import annotations

from decimal import Decimal

import pytest

from financial_brain.portfolio.capital_allocation_report import (
    CapitalAllocationInput, CapitalAllocationReportError, PositionExposure,
    build_capital_allocation_report,
)
from scripts.build_capital_allocation_report import build_report, main

BASIS = "a" * 64
SOURCE_A = "b" * 64
SOURCE_B = "c" * 64
POSITION_SOURCE = "d" * 64


def position(position_id="pos-1", *, key="issuer:reliance", amount="100", source=POSITION_SOURCE):
    return PositionExposure(position_id, key, amount, str(abs(Decimal(amount))),
                            f"ledger://{position_id}", source)


def allocation(desk, *, capital_id=None, capital="1000", pnl="50", evidence="OBSERVED_PAPER",
               period_start="2026-01-01", period_end="2026-01-31", basis=BASIS,
               return_id=None, source=SOURCE_A, positions=(), unresolved="0",
               unresolved_id=None, unresolved_source=None):
    return CapitalAllocationInput(
        desk, capital_id or f"capital-{desk}", capital, return_id or f"return-{desk}",
        period_start, period_end, basis, evidence, pnl, source, tuple(positions),
        unresolved, unresolved_id, unresolved_source,
    )


def test_report_only_combines_observed_paper_returns_in_matching_basis() -> None:
    report = build_capital_allocation_report(report_id="weekly", allocations=(
        allocation("equity", capital="1000", pnl="50"),
        allocation("options", capital="500", pnl="-10"),
        allocation("hypothetical", capital="9000", pnl="5000", evidence="HYPOTHETICAL"),
        allocation("unverified", capital="8000", pnl="700", evidence="UNVERIFIED"),
        allocation("different-period", period_end="2026-02-01"),
        allocation("different-basis", basis="e" * 64),
    ))
    groups = report["comparable_observed_paper_return_groups"]
    assert len(groups) == 3
    jan_group = next(row for row in groups if row["period_end"] == "2026-01-31"
                     and row["return_basis_sha256"] == BASIS)
    assert jan_group["desk_ids"] == ["equity", "options"]
    assert jan_group["net_pnl_inr"] == "40"
    assert jan_group["allocated_capital_inr"] == "1500"
    assert Decimal(jan_group["net_return_fraction"]) == Decimal("40") / Decimal("1500")
    assert {row["reason"] for row in report["excluded_return_records"]} == {
        "RETURN_EVIDENCE_HYPOTHETICAL", "RETURN_EVIDENCE_UNVERIFIED"}
    assert report["allocated_capital_inr_after_dedup"] == "3500"


def test_identical_cross_desk_position_is_counted_once_but_conflicts_fail() -> None:
    shared = position()
    report = build_capital_allocation_report(report_id="dup", allocations=(
        allocation("desk-a", positions=(shared,)), allocation("desk-b", positions=(shared,)),
    ))
    exposure = report["consolidated_exposure"]
    assert exposure["unique_position_count"] == 1
    assert exposure["duplicate_position_records_removed"] == 1
    assert exposure["signed_net_inr_by_key"] == {"ISSUER:RELIANCE": "100"}
    assert exposure["gross_inr_by_key"] == {"ISSUER:RELIANCE": "100"}

    with pytest.raises(CapitalAllocationReportError, match="conflicting source/exposure"):
        build_capital_allocation_report(report_id="conflict", allocations=(
            allocation("desk-a", positions=(shared,)),
            allocation("desk-b", positions=(position(amount="101"),)),
        ))


def test_signed_distinct_positions_net_but_gross_remains_sum() -> None:
    report = build_capital_allocation_report(report_id="hedged", allocations=(
        allocation("long", positions=(position("long", amount="120"),)),
        allocation("short", positions=(position("short", amount="-90"),)),
    ))
    exposure = report["consolidated_exposure"]
    assert exposure["signed_net_inr_by_key"] == {"ISSUER:RELIANCE": "30"}
    assert exposure["gross_inr_by_key"] == {"ISSUER:RELIANCE": "210"}


def test_hypothetical_exposures_and_capital_are_excluded_from_actual_paper_total() -> None:
    report = build_capital_allocation_report(report_id="hyp", allocations=(
        allocation("paper", positions=(position(),)),
        allocation("scenario", evidence="HYPOTHETICAL", positions=(
            position("scenario-pos", amount="10000", source=SOURCE_B),)),
    ))
    assert report["allocated_capital_inr_after_dedup"] == "1000"
    exposure = report["consolidated_exposure"]
    assert exposure["known_gross_inr"] == "100"
    assert exposure["excluded_non_observed_exposure_books"] == [
        {"desk_id": "scenario", "reason": "EXPOSURE_EVIDENCE_HYPOTHETICAL"}]


def test_reused_capital_and_return_ids_cannot_double_count() -> None:
    a = allocation("desk-a", capital_id="shared-capital", capital="1000", return_id="same-row")
    b = allocation("desk-b", capital_id="shared-capital", capital="1000", return_id="same-row")
    report = build_capital_allocation_report(report_id="dedup", allocations=(a, b))
    group = report["comparable_observed_paper_return_groups"][0]
    assert group["net_pnl_inr"] == "50"
    assert group["allocated_capital_inr"] == "1000"
    assert group["duplicate_return_records_removed"] == 1

    with pytest.raises(CapitalAllocationReportError, match="capital allocation ID conflicts"):
        build_capital_allocation_report(report_id="capital-conflict", allocations=(
            a, allocation("desk-b", capital_id="shared-capital", capital="900")))


def test_bad_source_hash_period_or_duplicate_desk_is_rejected() -> None:
    with pytest.raises(CapitalAllocationReportError, match="ISO calendar dates"):
        build_capital_allocation_report(report_id="bad-period", allocations=(
            allocation("bad", period_start="not-a-date"),))
    with pytest.raises(CapitalAllocationReportError, match="source hash"):
        build_capital_allocation_report(report_id="bad-hash", allocations=(
            allocation("bad", source="not-a-hash"),))
    valid = allocation("same")
    with pytest.raises(CapitalAllocationReportError, match="desk IDs must be unique"):
        build_capital_allocation_report(report_id="duplicate-desk", allocations=(valid, valid))


def test_unresolved_position_is_included_once_and_report_marks_reconciliation_limit() -> None:
    report = build_capital_allocation_report(report_id="unresolved", allocations=(
        allocation("desk-a", unresolved="300", unresolved_id="unknown-1",
                   unresolved_source="legacy://row-1"),
        allocation("desk-b", unresolved="300.00", unresolved_id="unknown-1",
                   unresolved_source="legacy://row-1"),
    ))
    exposure = report["consolidated_exposure"]
    assert exposure["unresolved_gross_inr"] == "300"
    assert exposure["unique_position_count"] == 1
    assert exposure["duplicate_position_records_removed"] == 1
    assert report["report_status"] == "DATA_SUPPLIED_REPORT_NOT_ACCOUNT_RECONCILED"
    assert len(report["report_sha256"]) == 64


def payload() -> dict[str, object]:
    return {"schema": "fb.capital_allocation_input.v1", "report_id": "frozen-2026-01",
            "allocations": [{
                "desk_id": "equity", "capital_allocation_id": "paper-capital-equity",
                "allocated_capital_inr": "1000", "return_record_id": "equity-return-1",
                "period_start": "2026-01-01", "period_end": "2026-01-31",
                "return_basis_sha256": BASIS, "evidence_class": "OBSERVED_PAPER",
                "net_pnl_inr": "25", "source_sha256": SOURCE_A,
                "positions": [{"position_id": "position-1", "exposure_key": "issuer:reliance",
                               "signed_inr": "100", "gross_inr": "100",
                               "source_ref": "ledger://position-1",
                               "source_sha256": POSITION_SOURCE}],
                "unresolved_gross_inr": "0", "unresolved_position_id": None,
                "unresolved_source_ref": None,
            }]}


def test_cli_schema_is_strict_and_report_reproducible() -> None:
    data = payload()
    result_a = build_report(data)
    result_b = build_report(data)
    assert result_a == result_b
    with pytest.raises(ValueError, match="exactly schema"):
        build_report({**data, "extra": True})
    with pytest.raises(ValueError, match="unsupported"):
        build_report({**data, "schema": "unknown"})
    bad = payload()
    bad["allocations"] = [{**bad["allocations"][0], "unexpected": 1}]
    with pytest.raises(ValueError, match="documented allocation fields"):
        build_report(bad)


def test_cli_writes_report_and_refuses_to_overwrite_input(tmp_path) -> None:
    source = tmp_path / "input.json"
    target = tmp_path / "out" / "report.json"
    import json

    source.write_text(json.dumps(payload()), encoding="utf-8")
    assert main([str(source), str(target)]) == 0
    rendered = target.read_text(encoding="utf-8")
    assert '"report_status": "DATA_SUPPLIED_REPORT_NOT_ACCOUNT_RECONCILED"' in rendered
    with pytest.raises(ValueError, match="cannot overwrite"):
        main([str(source), str(source)])
