from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

import pytest

from financial_brain.forward_edge.owner_economic_report import (
    OwnerEconomicReportError,
    build_owner_economic_report,
)


HASH = "a" * 64
AS_OF = datetime(2026, 12, 1, 4, tzinfo=timezone.utc)
SOURCE_AVAILABLE = "2026-12-01T03:29:59Z"


def frozen_report(status):
    body = {"schema": "fb.test.robustness.v1", "status": status, "metric": 0.001}
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    return body


def inputs():
    return {
        "as_of_utc": AS_OF,
        "source_package_sha256": HASH,
        "closed_trades": [
            {"trade_id": "trade-1", "family_id": "swing", "session_date": "2026-11-30",
             "status": "CLOSED", "gross_pnl_inr": 110, "total_costs_inr": 10,
             "net_pnl_inr": 100, "reason_codes": ["MOMENTUM", "LIQUIDITY_OK"],
             "source_sha256": HASH},
            {"trade_id": "trade-2", "family_id": "intraday", "session_date": "2026-11-30",
             "status": "CLOSED", "gross_pnl_inr": -30, "total_costs_inr": 5,
             "net_pnl_inr": -35, "reason_codes": ["BREAKOUT"], "source_sha256": HASH},
        ],
        "fee_lines": [
            {"fee_line_id": "fee-1", "trade_id": "trade-1", "cost_category": "BROKERAGE",
             "amount_inr": 10, "source_sha256": HASH},
            {"fee_line_id": "fee-2", "trade_id": "trade-2", "cost_category": "TAXES",
             "amount_inr": 5, "source_sha256": HASH},
        ],
        "rejected_candidates": [
            {"candidate_id": "candidate-1", "reason": "COST_GATE",
             "decision_at_utc": "2026-11-30T09:15:00+05:30", "source_sha256": HASH},
        ],
        "open_position_marks": [
            {"position_id": "position-1", "family_id": "swing",
             "marked_at_utc": "2026-12-01T03:30:00Z",
             "source_available_at_utc": SOURCE_AVAILABLE,
             "unrealized_pnl_inr": -20, "source_sha256": HASH},
        ],
        "robustness_reports": {
            "regime_calendar": frozen_report("DISTRIBUTED_ACROSS_REGIMES_AND_BLOCKS"),
            "matched_benchmark": frozen_report("PASS"),
            "cost_stress": frozen_report("PASS"),
        },
        "cash_gates": {
            "data_rights": "GREEN", "compliance": "GREEN", "liquidity": "GREEN",
            "cash_positions": "GREEN", "unresolved_orders": "GREEN", "forward_evidence": "RED",
        },
    }


def test_owner_report_separates_realized_and_unrealized_and_explains_cash_gate():
    report = build_owner_economic_report(**inputs())
    assert report["economic_status"] == "PROFIT_EVIDENCE_READY_FOR_REVIEW_CASH_GATED"
    assert report["gross_pnl_inr"] == 80
    assert report["total_costs_inr"] == 15
    assert report["net_realized_pnl_inr"] == 65
    assert report["net_losses_inr"] == 35
    assert report["by_strategy_family"]["swing"]["net_pnl_inr"] == 100
    assert report["by_strategy_family"]["intraday"]["net_pnl_inr"] == -35
    assert report["open_position_unrealized_pnl_inr"] == -20
    assert report["cash_gates_blocking"] == ["forward_evidence"]
    assert report["physical_cash_trading_authorized"] is False
    assert report["reason_attribution_is_non_additive"] is True
    assert len(report["report_sha256"]) == 64


def test_empty_closed_trades_does_not_infer_profit_from_marks():
    data = inputs()
    data["closed_trades"] = []
    data["fee_lines"] = []
    report = build_owner_economic_report(**data)
    assert report["economic_status"] == "INSUFFICIENT_EVIDENCE_NO_CLOSED_TRADES_CASH_GATED"
    assert report["net_realized_pnl_inr"] == 0
    assert report["open_position_unrealized_pnl_inr"] == -20


def test_cost_mismatches_and_fee_lines_without_closed_trade_are_rejected():
    data = inputs()
    data["closed_trades"][0]["net_pnl_inr"] = 105
    with pytest.raises(OwnerEconomicReportError, match="gross less costs"):
        build_owner_economic_report(**data)

    data = inputs()
    data["fee_lines"][0]["trade_id"] = "missing-trade"
    data["closed_trades"][0]["total_costs_inr"] = 0
    data["closed_trades"][0]["net_pnl_inr"] = data["closed_trades"][0]["gross_pnl_inr"]
    data["fee_lines"][0]["amount_inr"] = 0
    with pytest.raises(OwnerEconomicReportError, match="absent from closed outcomes"):
        build_owner_economic_report(**data)


def test_invalid_robustness_or_future_open_mark_cannot_support_owner_claim():
    data = inputs()
    data["robustness_reports"]["cost_stress"]["status"] = "BROKEN"
    with pytest.raises(OwnerEconomicReportError, match="checksum"):
        build_owner_economic_report(**data)

    data = inputs()
    data["open_position_marks"][0]["marked_at_utc"] = "2027-01-01T00:00:00Z"
    with pytest.raises(OwnerEconomicReportError, match="report times"):
        build_owner_economic_report(**data)
