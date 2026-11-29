from dataclasses import replace
from datetime import date

import pytest

from financial_brain.learning.monthly_equity_economics import (
    MonthlyEquityEconomicsError,
    MonthlyEquityObservation,
    report_monthly_equity_economics,
)


def _jan():
    return MonthlyEquityObservation(
        "2026-01", date(2026, 1, 1), date(2026, 1, 31),
        1000, 800, 200, 20, 5, 1, 2, 0, 1024, ("a" * 64, "b" * 64),
    )


def test_monthly_equity_reconciles_distributions_cash_costs_and_cash_drag():
    report = report_monthly_equity_economics(observations=(_jan(),))
    month = report["months"][0]
    assert month["net_pnl_inr"] == "24"
    assert month["monthly_net_return"] == "0.024"
    assert month["gross_invested_asset_return"] == "0.03125"
    assert month["modeled_cash_drag_inr"] == "5.25000"
    assert report["distribution_total_inr"] == "5"
    assert report["cash_interest_total_inr"] == "1"
    assert report["compounded_net_return"] == "0.024"
    assert len(report["report_sha256"]) == 64


def test_cash_only_month_has_explicit_interest_but_no_invented_drag():
    cash_month = MonthlyEquityObservation(
        "2026-01", date(2026, 1, 1), date(2026, 1, 31),
        1000, 0, 1000, 0, 0, 1, 0, 0, 1001, ("c" * 64,),
    )
    report = report_monthly_equity_economics(observations=(cash_month,))
    assert report["months"][0]["monthly_net_return"] == "0.001"
    assert report["months"][0]["modeled_cash_drag_inr"] is None


def test_external_flow_reconciles_equity_but_is_not_counted_as_pnl():
    row = replace(_jan(), external_flow_inr=100, closing_equity_inr=1124)
    report = report_monthly_equity_economics(observations=(row,))
    assert report["net_pnl_inr"] == "24"
    assert report["months"][0]["closing_equity_inr"] == "1124"


@pytest.mark.parametrize("mutate, message", [
    (lambda row: replace(row, closing_equity_inr=999), "reconciliation"),
    (lambda row: replace(row, evidence_sha256=()), "source-event"),
    (lambda row: replace(row, month_end=date(2026, 2, 1)), "belong"),
])
def test_invalid_monthly_inputs_fail_closed(mutate, message):
    with pytest.raises(MonthlyEquityEconomicsError, match=message):
        report_monthly_equity_economics(observations=(mutate(_jan()),))


def test_missing_months_are_not_silently_filled_as_cash_sessions():
    feb = MonthlyEquityObservation(
        "2026-03", date(2026, 3, 1), date(2026, 3, 31),
        1024, 0, 1024, 0, 0, 0, 0, 0, 1024, ("d" * 64,),
    )
    with pytest.raises(MonthlyEquityEconomicsError, match="contiguous"):
        report_monthly_equity_economics(observations=(_jan(), feb))
