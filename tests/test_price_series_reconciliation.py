from datetime import date
from typing import Literal, cast

import pytest

from financial_brain.features.price_series import (
    PriceAction,
    PriceSeriesError,
    RawClose,
    reconcile_price_series,
)


D1 = date(2026, 1, 1)
D2 = date(2026, 1, 2)
D3 = date(2026, 1, 5)


def test_raw_split_adjusted_and_total_return_series_are_distinct_and_reconcile_split():
    result = reconcile_price_series(
        [RawClose(D1, 100), RawClose(D2, 20), RawClose(D3, 21)],
        [PriceAction(D2, "SPLIT", 1, 5)])
    assert [row["close"] for row in result["raw_close"]] == [100, 20, 21]
    assert [row["close"] for row in result["split_adjusted_close"]] == pytest.approx([20, 20, 21])
    assert [row["value"] for row in result["total_return_index"]] == pytest.approx([100, 100, 105])
    assert result["period_reconciliation"][0]["split_adjusted_return"] == pytest.approx(0)
    assert result["period_reconciliation"][0]["total_return"] == pytest.approx(0)
    assert result["action_coverage"] == "COMPLETE_FOR_SUPPLIED_ACTIONS"


def test_cash_dividend_is_separate_from_split_adjusted_price_and_in_total_return():
    result = reconcile_price_series(
        [RawClose(D1, 100), RawClose(D2, 97)],
        [PriceAction(D2, "DIVIDEND", amount=3)])
    assert [row["close"] for row in result["split_adjusted_close"]] == [100, 97]
    assert [row["value"] for row in result["total_return_index"]] == pytest.approx([100, 100])
    assert [row["close"] for row in result["total_return_price"]] == pytest.approx([100, 100])
    assert result["period_reconciliation"][0]["total_return"] == pytest.approx(0)


def test_split_and_post_split_dividend_apply_to_pre_action_share_count():
    result = reconcile_price_series(
        [RawClose(D1, 100), RawClose(D2, 48)],
        [PriceAction(D2, "SPLIT", 1, 2), PriceAction(D2, "DIVIDEND", amount=1)])
    assert [row["close"] for row in result["split_adjusted_close"]] == pytest.approx([50, 48])
    assert result["period_reconciliation"][0]["share_multiplier"] == 2
    assert result["period_reconciliation"][0]["total_return"] == pytest.approx(-.02)
    assert result["total_return_index"][-1]["value"] == pytest.approx(98)


@pytest.mark.parametrize("prices, actions, message", [
    ([RawClose(D1, 100)], [], "at least two"),
    ([RawClose(D2, 10), RawClose(D1, 11)], [], "strictly increasing"),
    ([RawClose(D1, 0), RawClose(D2, 10)], [], "positive finite"),
    ([RawClose(D1, 100), RawClose(D2, 20)], [PriceAction(D2, "SPLIT", 1, None)], "valid share ratios"),
    ([RawClose(D1, 100), RawClose(D2, 97)], [PriceAction(D2, "DIVIDEND", amount=100)], "below prior close"),
    ([RawClose(D1, 100), RawClose(D2, 10)], [PriceAction(D3, "SPLIT", 1, 10)], "matching ex-date"),
    ([RawClose(D1, 100), RawClose(D2, 10)],
     [PriceAction(D2, cast(Literal["SPLIT", "BONUS", "DIVIDEND"], "RIGHTS"))], "only split"),
])
def test_ambiguous_or_invalid_price_action_arithmetic_is_refused(prices, actions, message):
    with pytest.raises(PriceSeriesError, match=message):
        reconcile_price_series(prices, actions)

