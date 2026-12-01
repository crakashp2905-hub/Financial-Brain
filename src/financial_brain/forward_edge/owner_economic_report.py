"""Owner-facing summary of realized paper economics, losses, robustness, and cash gates."""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from typing import Any


class OwnerEconomicReportError(ValueError):
    """Owner report evidence is malformed, inconsistent, or untraceable."""


_SHA = re.compile(r"^[0-9a-f]{64}$")
_CASH_GATES = (
    "data_rights", "compliance", "liquidity", "cash_positions", "unresolved_orders",
    "forward_evidence",
)
_ROBUSTNESS_GATES = ("regime_calendar", "matched_benchmark", "cost_stress")


def _hash(value: object) -> bool:
    return isinstance(value, str) and bool(_SHA.fullmatch(value))


def _money(row: Mapping[str, object], field: str) -> float:
    value = row.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise OwnerEconomicReportError(f"{field} must be finite numeric data")
    return float(value)


def _timestamp(value: object, field: str) -> datetime:
    if not isinstance(value, str):
        raise OwnerEconomicReportError(f"{field} must be an ISO timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise OwnerEconomicReportError(f"{field} must be an ISO timestamp") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise OwnerEconomicReportError(f"{field} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _verify_report(report: object, name: str) -> dict[str, Any]:
    if not isinstance(report, dict) or not _hash(report.get("report_sha256")):
        raise OwnerEconomicReportError(f"{name} report and digest are required")
    core = {key: value for key, value in report.items() if key != "report_sha256"}
    digest = hashlib.sha256(json.dumps(core, sort_keys=True, separators=(",", ":"),
                                      ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    if digest != report["report_sha256"]:
        raise OwnerEconomicReportError(f"{name} report checksum is invalid")
    return report


def build_owner_economic_report(*, as_of_utc: datetime,
                                source_package_sha256: str,
                                closed_trades: Sequence[Mapping[str, object]],
                                fee_lines: Sequence[Mapping[str, object]],
                                rejected_candidates: Sequence[Mapping[str, object]],
                                open_position_marks: Sequence[Mapping[str, object]],
                                robustness_reports: Mapping[str, Mapping[str, object]],
                                cash_gates: Mapping[str, str]) -> dict[str, object]:
    """Summarize supplied frozen evidence; no data or profitability is inferred.

    P&L is reported only from realized closed-trade rows after their itemized costs. Open
    marks remain a separate unrealized section; no close is synthesized. Gate inputs and the
    source-package digest are caller supplied and remain subject to independent verification.
    """
    as_of = _timestamp(as_of_utc.isoformat(), "report as-of")
    if not _hash(source_package_sha256):
        raise OwnerEconomicReportError("source evidence-package SHA-256 is required")
    if not isinstance(closed_trades, Sequence) or not isinstance(fee_lines, Sequence) \
            or not isinstance(rejected_candidates, Sequence) or not isinstance(open_position_marks, Sequence):
        raise OwnerEconomicReportError("trades, fees, rejections, and open marks must be explicit sequences")
    if set(robustness_reports) != set(_ROBUSTNESS_GATES):
        raise OwnerEconomicReportError("all regime, matched-benchmark, and cost-stress reports are required")
    if set(cash_gates) != set(_CASH_GATES):
        raise OwnerEconomicReportError("all frozen production cash gates are required")
    if any(value not in {"GREEN", "AMBER", "RED"} for value in cash_gates.values()):
        raise OwnerEconomicReportError("cash gate states must be GREEN, AMBER, or RED")

    costs_by_trade: dict[str, float] = defaultdict(float)
    fee_totals: dict[str, float] = defaultdict(float)
    seen_fee_ids: set[str] = set()
    for fee in fee_lines:
        trade_id = fee.get("trade_id")
        fee_id = fee.get("fee_line_id")
        category = fee.get("cost_category")
        if (not isinstance(trade_id, str) or not trade_id.strip()
                or not isinstance(fee_id, str) or not fee_id.strip() or fee_id in seen_fee_ids
                or not isinstance(category, str) or not category.strip()):
            raise OwnerEconomicReportError("each fee line needs unique identity, trade, and cost category")
        seen_fee_ids.add(fee_id)
        if not _hash(fee.get("source_sha256")):
            raise OwnerEconomicReportError("every fee line requires a source SHA-256")
        amount = _money(fee, "amount_inr")
        if amount < 0:
            raise OwnerEconomicReportError("fee line amount cannot be negative")
        costs_by_trade[trade_id] += amount
        fee_totals[category] += amount

    seen_trade_ids: set[str] = set()
    by_family: dict[str, list[dict[str, object]]] = defaultdict(list)
    by_month: dict[str, list[float]] = defaultdict(list)
    by_reason: dict[str, list[float]] = defaultdict(list)
    trade_rows: list[dict[str, object]] = []
    for trade in closed_trades:
        trade_id, family = trade.get("trade_id"), trade.get("family_id")
        if (not isinstance(trade_id, str) or not trade_id.strip() or trade_id in seen_trade_ids
                or not isinstance(family, str) or not family.strip()):
            raise OwnerEconomicReportError("closed trade IDs and strategy family IDs must be unique/non-empty")
        seen_trade_ids.add(trade_id)
        if trade.get("status") != "CLOSED" or not _hash(trade.get("source_sha256")):
            raise OwnerEconomicReportError("only source-hashed, explicitly CLOSED trade records count as realized P&L")
        day_value = trade.get("session_date")
        if not isinstance(day_value, str):
            raise OwnerEconomicReportError("closed trades require session_date")
        try:
            day = date.fromisoformat(day_value)
        except ValueError as error:
            raise OwnerEconomicReportError("session_date must be an ISO date") from error
        gross = _money(trade, "gross_pnl_inr")
        costs = _money(trade, "total_costs_inr")
        net = _money(trade, "net_pnl_inr")
        if costs < 0 or not math.isclose(costs_by_trade.get(trade_id, 0.0), costs,
                                         rel_tol=1e-9, abs_tol=0.01):
            raise OwnerEconomicReportError(f"itemized fees do not reconcile for closed trade {trade_id}")
        if not math.isclose(gross - costs, net, rel_tol=1e-9, abs_tol=0.01):
            raise OwnerEconomicReportError(f"gross less costs does not reconcile for closed trade {trade_id}")
        reasons = trade.get("reason_codes")
        if not isinstance(reasons, (list, tuple)) or any(not isinstance(code, str) or not code.strip()
                                                         for code in reasons):
            raise OwnerEconomicReportError("closed trades require explicit reason_codes")
        row = {"trade_id": trade_id, "family_id": family, "session_date": day_value,
               "gross_pnl_inr": gross, "total_costs_inr": costs, "net_pnl_inr": net,
               "reason_codes": sorted(set(reasons)), "source_sha256": trade["source_sha256"]}
        trade_rows.append(row)
        by_family[family].append(row)
        by_month[day.strftime("%Y-%m")].append(net)
        for reason in set(reasons):
            by_reason[reason].append(net)
    def total(rows: Sequence[Mapping[str, object]], field: str) -> float:
        values = [_money(row, field) for row in rows]
        return sum(values)

    def count_where(rows: Sequence[Mapping[str, object]], field: str, *, positive: bool) -> int:
        values = [_money(row, field) for row in rows]
        if positive:
            return sum(1 for value in values if value > 0)
        return sum(1 for value in values if value < 0)

    orphan_fee_trades = sorted(set(costs_by_trade) - seen_trade_ids)
    if orphan_fee_trades:
        raise OwnerEconomicReportError(f"fee lines reference trades absent from closed outcomes: {orphan_fee_trades[:10]}")

    family_report: dict[str, dict[str, int | float | bool]] = {}
    for family, rows in sorted(by_family.items()):
        net = total(rows, "net_pnl_inr")
        family_report[family] = {"closed_trades": len(rows),
                                 "gross_pnl_inr": total(rows, "gross_pnl_inr"),
                                 "costs_inr": total(rows, "total_costs_inr"),
                                 "net_pnl_inr": net,
                                 "profitable": net > 0}
    monthly: dict[str, dict[str, int | float]] = {month: {"closed_trades": len(values), "net_pnl_inr": sum(values)}
               for month, values in sorted(by_month.items())}
    reason_report: dict[str, dict[str, int | float]] = {reason: {"closed_trade_count": len(values), "net_pnl_inr": sum(values)}
                     for reason, values in sorted(by_reason.items())}

    open_rows: list[dict[str, object]] = []
    seen_position_ids: set[str] = set()
    for mark in open_position_marks:
        if (not isinstance(mark.get("position_id"), str) or not str(mark["position_id"]).strip()
                or not isinstance(mark.get("family_id"), str) or not str(mark["family_id"]).strip()
                or not _hash(mark.get("source_sha256"))):
            raise OwnerEconomicReportError("open marks require position, family, and source identity")
        position_id = str(mark["position_id"])
        if position_id in seen_position_ids:
            raise OwnerEconomicReportError("open position mark IDs must be unique")
        seen_position_ids.add(position_id)
        marked_at = _timestamp(mark.get("marked_at_utc"), "open mark time")
        source_at = _timestamp(mark.get("source_available_at_utc"), "open mark source time")
        if marked_at > as_of or source_at > marked_at:
            raise OwnerEconomicReportError("open marks must be available by their valuation and report times")
        unrealized = _money(mark, "unrealized_pnl_inr")
        open_rows.append({"position_id": mark["position_id"], "family_id": mark["family_id"],
                          "marked_at_utc": marked_at.isoformat(), "unrealized_pnl_inr": unrealized,
                          "source_sha256": mark["source_sha256"]})

    rejection_rows: list[dict[str, object]] = []
    seen_candidate_ids: set[str] = set()
    for candidate in rejected_candidates:
        candidate_id, reason = candidate.get("candidate_id"), candidate.get("reason")
        if (not isinstance(candidate_id, str) or not candidate_id.strip()
                or not isinstance(reason, str) or not reason.strip()
                or not _hash(candidate.get("source_sha256"))):
            raise OwnerEconomicReportError("rejected candidates require identity, reason, and source SHA-256")
        candidate_key = str(candidate_id)
        if candidate_key in seen_candidate_ids:
            raise OwnerEconomicReportError("rejected candidate IDs must be unique")
        seen_candidate_ids.add(candidate_key)
        decision_at = _timestamp(candidate.get("decision_at_utc"), "rejected decision time")
        if decision_at > as_of:
            raise OwnerEconomicReportError("rejected candidate cannot postdate report as-of")
        rejection_rows.append({"candidate_id": candidate_id, "reason": reason,
                               "decision_at_utc": decision_at.isoformat(),
                               "source_sha256": candidate["source_sha256"]})

    verified_robustness = {name: _verify_report(robustness_reports[name], name)
                           for name in _ROBUSTNESS_GATES}
    robustness_status = {
        "regime_calendar": verified_robustness["regime_calendar"].get("status"),
        "matched_benchmark": verified_robustness["matched_benchmark"].get("status"),
        "cost_stress": verified_robustness["cost_stress"].get("status"),
        "all_reports_hash_valid": True,
    }
    cash_gate_status = dict(sorted(cash_gates.items()))
    blocked_cash_gates = [name for name in _CASH_GATES if cash_gate_status[name] != "GREEN"]
    net_total = total(trade_rows, "net_pnl_inr")
    losses = [_money(row, "net_pnl_inr") for row in trade_rows]
    loss_total = sum(-value for value in losses if value < 0)
    if not trade_rows:
        economic_status = "INSUFFICIENT_EVIDENCE_NO_CLOSED_TRADES"
    elif net_total <= 0:
        economic_status = "OBSERVED_NET_LOSS"
    elif any(value not in {"PASS", "DISTRIBUTED_ACROSS_REGIMES_AND_BLOCKS"}
             for value in robustness_status.values() if value != True):
        economic_status = "PROFIT_NOT_ROBUSTLY_CONFIRMED"
    else:
        economic_status = "PROFIT_EVIDENCE_READY_FOR_REVIEW"
    if blocked_cash_gates:
        economic_status += "_CASH_GATED"

    body: dict[str, object] = {
        "schema": "fb.owner-economic-report.v1",
        "as_of_utc": as_of.isoformat(),
        "source_package_sha256": source_package_sha256,
        "economic_status": economic_status,
        "closed_trade_count": len(trade_rows),
        "gross_pnl_inr": total(trade_rows, "gross_pnl_inr"),
        "itemized_costs_inr": dict(sorted(fee_totals.items())),
        "total_costs_inr": sum(fee_totals.values()),
        "net_realized_pnl_inr": net_total,
        "net_losses_inr": loss_total,
        "winning_trade_count": count_where(trade_rows, "net_pnl_inr", positive=True),
        "losing_trade_count": count_where(trade_rows, "net_pnl_inr", positive=False),
        "by_strategy_family": family_report,
        "by_month": monthly,
        "decision_reason_attribution": reason_report,
        "reason_attribution_is_non_additive": True,
        "closed_trades": sorted(trade_rows, key=lambda row: str(row["trade_id"])),
        "rejected_candidates": sorted(rejection_rows, key=lambda row: str(row["candidate_id"])),
        "open_positions": sorted(open_rows, key=lambda row: str(row["position_id"])),
        "open_position_unrealized_pnl_inr": total(open_rows, "unrealized_pnl_inr"),
        "robustness": robustness_status,
        "cash_gates": cash_gate_status,
        "cash_gates_blocking": blocked_cash_gates,
        "physical_cash_trading_authorized": False,
        "interpretation": ("No closed-trade P&L is reported as profitable when the realized cohort is empty. "
                           "Open marks remain unrealized; this report grants no order authority."),
    }
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    return body
