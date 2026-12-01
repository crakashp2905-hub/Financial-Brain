from copy import deepcopy

import pytest

from financial_brain.execution.strategy_small_account_sweep import (
    StrategySmallAccountError,
    sweep_frozen_strategies,
)


def _inputs():
    return {
        "books": {
            "H005": [{"ticker": "ABC", "weight": 0.5}, {"ticker": "XYZ", "weight": 0.5}],
            "H003": [{"ticker": "ABC", "weight": 0.25}, {"ticker": "XYZ", "weight": 0.75}],
            "P3": [{"ticker": "ABC", "weight": 0.75}, {"ticker": "XYZ", "weight": 0.25}],
        },
        "prices": {"ABC": 1000.0, "XYZ": 40_000.0},
        "gross_return_by_symbol": {"ABC": 0.08, "XYZ": -0.02},
        "snapshot_id": "fixture-2026-11-27-close-v1",
    }


def test_three_frozen_books_are_compared_at_the_requested_account_sizes():
    result = sweep_frozen_strategies(**_inputs())
    assert result["account_sizes_inr"] == [50_000.0, 200_000.0, 1_000_000.0]
    assert set(result["strategies"]) == {"H005", "H003", "P3"}
    h005 = result["strategies"]["H005"]
    points = h005["scenarios"]
    assert [point["account_size_inr"] for point in points] == [50_000, 200_000, 1_000_000]
    assert "XYZ" not in points[0]["shares_by_symbol"]
    assert points[0]["cash_inr"] > 0  # whole-share clipping strands small-account capital
    assert all(point["total_cost_inr"] >= point["brokerage_inr"] for point in points)
    assert h005["weights_optimized"] is False
    assert result["strategy_weights_optimized"] is False
    assert len(result["report_sha256"]) == 64


@pytest.mark.parametrize("change, message", [
    ({"books": {"H005": [], "H003": [], "P3": []}}, "non-empty"),
    ({"books": {"H005": [], "H003": [], "OTHER": []}}, "exactly H005"),
    ({"prices": {"ABC": 0}}, "finite and positive"),
    ({"snapshot_id": ""}, "snapshot ID"),
])
def test_invalid_snapshot_and_strategy_inputs_fail_closed(change, message):
    inputs = _inputs() | change
    with pytest.raises(StrategySmallAccountError, match=message):
        sweep_frozen_strategies(**inputs)


def test_report_uses_same_frozen_weights_for_every_account_size():
    inputs = _inputs()
    frozen = deepcopy(inputs["books"]["H003"])
    result = sweep_frozen_strategies(**inputs)
    assert inputs["books"]["H003"] == frozen
    assert result["strategies"]["H003"]["weights_optimized"] is False
