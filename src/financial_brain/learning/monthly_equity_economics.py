"""Reconciled monthly equity-book returns including cash yield and distributions."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext


class MonthlyEquityEconomicsError(ValueError):
    """Monthly book economics are incomplete, unreconciled, or not evidence-pinned."""


def _decimal(value: object, field: str) -> Decimal:
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise MonthlyEquityEconomicsError(f"{field} must be decimal") from exc
    if not parsed.is_finite():
        raise MonthlyEquityEconomicsError(f"{field} must be finite")
    return parsed


@dataclass(frozen=True, slots=True)
class MonthlyEquityObservation:
    month: str
    month_start: date
    month_end: date
    opening_equity_inr: Decimal | str | int | float
    average_invested_capital_inr: Decimal | str | int | float
    average_idle_cash_inr: Decimal | str | int | float
    gross_price_pnl_inr: Decimal | str | int | float
    net_distribution_inr: Decimal | str | int | float
    cash_interest_inr: Decimal | str | int | float
    execution_cost_inr: Decimal | str | int | float
    external_flow_inr: Decimal | str | int | float
    closing_equity_inr: Decimal | str | int | float
    evidence_sha256: tuple[str, ...]


def _next_month(month: str) -> str:
    year, number = (int(value) for value in month.split("-", 1))
    return f"{year + 1:04d}-01" if number == 12 else f"{year:04d}-{number + 1:02d}"


def report_monthly_equity_economics(*, observations: tuple[MonthlyEquityObservation, ...],
                                    reconciliation_tolerance_inr: Decimal | str | int = "0.01"
                                    ) -> dict[str, object]:
    """Build a cash-aware and distribution-aware monthly return series.

    ``gross_price_pnl_inr`` must exclude distributions. External flows reconcile capital
    but are excluded from investment P&L. Cash drag is an explicit opening opportunity-cost
    scenario using the observed book's gross total asset return as a reinvestment proxy.
    """
    tolerance = _decimal(reconciliation_tolerance_inr, "reconciliation tolerance")
    if tolerance < 0 or not observations:
        raise MonthlyEquityEconomicsError("observations and non-negative reconciliation tolerance are required")
    rows: list[dict[str, object]] = []
    with localcontext() as context:
        context.prec = 34
        wealth = Decimal(1)
        prior_month = None
        for row in observations:
            if (not isinstance(row.month, str) or len(row.month) != 7
                    or row.month[4:5] != "-" or not row.month[:4].isdigit()
                    or not row.month[5:].isdigit() or not 1 <= int(row.month[5:]) <= 12):
                raise MonthlyEquityEconomicsError("month must be YYYY-MM")
            if prior_month is not None and row.month != _next_month(prior_month):
                raise MonthlyEquityEconomicsError("monthly observations must be contiguous with no implicit cash months")
            if (row.month_start >= row.month_end or row.month_start.strftime("%Y-%m") != row.month
                    or row.month_end.strftime("%Y-%m") != row.month):
                raise MonthlyEquityEconomicsError("month start/end must belong to the declared month")
            amounts = {name: _decimal(getattr(row, name), name) for name in (
                "opening_equity_inr", "average_invested_capital_inr", "average_idle_cash_inr",
                "gross_price_pnl_inr", "net_distribution_inr", "cash_interest_inr",
                "execution_cost_inr", "external_flow_inr", "closing_equity_inr")}
            opening = amounts["opening_equity_inr"]
            invested = amounts["average_invested_capital_inr"]
            idle_cash = amounts["average_idle_cash_inr"]
            if opening <= 0 or invested < 0 or idle_cash < 0 or invested + idle_cash <= 0:
                raise MonthlyEquityEconomicsError("equity and average invested/cash balances must be valid")
            if amounts["execution_cost_inr"] < 0:
                raise MonthlyEquityEconomicsError("execution costs must be non-negative")
            hashes = row.evidence_sha256
            if (not hashes or any(not isinstance(value, str) or len(value) != 64
                                  or any(char not in "0123456789abcdef" for char in value)
                                  for value in hashes)):
                raise MonthlyEquityEconomicsError("each month requires valid source-event SHA-256 evidence")
            net_pnl = (amounts["gross_price_pnl_inr"] + amounts["net_distribution_inr"]
                       + amounts["cash_interest_inr"] - amounts["execution_cost_inr"])
            expected_close = opening + net_pnl + amounts["external_flow_inr"]
            if abs(expected_close - amounts["closing_equity_inr"]) > tolerance:
                raise MonthlyEquityEconomicsError(f"{row.month} equity fails cash/P&L reconciliation")
            monthly_return = net_pnl / opening
            if monthly_return <= -1:
                raise MonthlyEquityEconomicsError("monthly net return cannot exhaust account equity")
            gross_asset_return = ((amounts["gross_price_pnl_inr"] + amounts["net_distribution_inr"])
                                  / invested if invested > 0 else None)
            cash_drag = (idle_cash * gross_asset_return - amounts["cash_interest_inr"]
                         if gross_asset_return is not None else None)
            wealth *= Decimal(1) + monthly_return
            rows.append({"month": row.month, "opening_equity_inr": str(opening),
                         "average_invested_capital_inr": str(invested),
                         "average_idle_cash_inr": str(idle_cash),
                         "gross_price_pnl_inr": str(amounts["gross_price_pnl_inr"]),
                         "net_distribution_inr": str(amounts["net_distribution_inr"]),
                         "cash_interest_inr": str(amounts["cash_interest_inr"]),
                         "execution_cost_inr": str(amounts["execution_cost_inr"]),
                         "external_flow_inr": str(amounts["external_flow_inr"]),
                         "net_pnl_inr": str(net_pnl), "monthly_net_return": str(monthly_return),
                         "gross_invested_asset_return": (None if gross_asset_return is None
                                                          else str(gross_asset_return)),
                         "modeled_cash_drag_inr": None if cash_drag is None else str(cash_drag),
                         "closing_equity_inr": str(amounts["closing_equity_inr"]),
                         "evidence_sha256": list(hashes)})
            prior_month = row.month
    body: dict[str, object] = {
        "schema": "fb.learning.monthly_equity_economics.v1", "months": rows,
        "compounded_net_return": str(wealth - Decimal(1)),
        "net_pnl_inr": str(sum((_decimal(item["net_pnl_inr"], "net P&L") for item in rows), Decimal(0))),
        "distribution_total_inr": str(sum((_decimal(item["net_distribution_inr"], "distribution")
                                           for item in rows), Decimal(0))),
        "cash_interest_total_inr": str(sum((_decimal(item["cash_interest_inr"], "cash interest")
                                            for item in rows), Decimal(0))),
        "modeled_cash_drag_total_inr": str(sum((_decimal(item["modeled_cash_drag_inr"], "cash drag")
                                                 for item in rows if item["modeled_cash_drag_inr"] is not None),
                                                Decimal(0))),
        "limitations": ["CASH_DRAG_IS_COUNTERFACTUAL_REINVESTMENT_SCENARIO",
                        "PRICE_PNL_MUST_EXCLUDE_DISTRIBUTIONS",
                        "CALLER_PROVIDES_POINT_IN_TIME_RECONCILED_MONTHLY_VALUES"],
    }
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return body
