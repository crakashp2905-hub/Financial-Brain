from __future__ import annotations

import json
from pathlib import Path

import pytest

from financial_brain.research.backtest_output_verifier import (
    BacktestVerificationError,
    recompute_metrics,
    verify_submission,
)


def _submission() -> dict[str, object]:
    trades = [
        {"trade_id": "a", "gross_pnl_inr": "125.00", "costs_inr": "25.00"},
        {"trade_id": "b", "gross_pnl_inr": "-40.00", "costs_inr": "10.00"},
        {"trade_id": "c", "gross_pnl_inr": "0.00", "costs_inr": "5.00"},
    ]
    metrics = recompute_metrics(trades)
    return {"schema": "fb.backtest-submission.v1", "trades": trades, "metrics": metrics}


def test_recomputes_costed_metrics_from_raw_trade_rows() -> None:
    report = verify_submission(_submission())
    assert report["verified"] is True
    assert report["recomputed_metrics"] == {
        "trade_count": "3",
        "gross_pnl_inr": "85.00",
        "total_costs_inr": "40.00",
        "net_pnl_inr": "45.00",
        "win_rate": "0.33333333",
        "profit_factor": "1.81818182",
        "expectancy_net_inr": "15.00",
    }


def test_detects_fabricated_metrics_and_requires_exact_metric_surface() -> None:
    submission = _submission()
    submission["metrics"] = {**submission["metrics"], "net_pnl_inr": "45000.00"}
    report = verify_submission(submission)
    assert report["verified"] is False
    assert report["mismatches"]["net_pnl_inr"]["recomputed"] == "45.00"
    with pytest.raises(BacktestVerificationError, match="exactly"):
        verify_submission({**_submission(), "metrics": {"net_pnl_inr": "45.00"}})


@pytest.mark.parametrize("trades", [
    [],
    [{"trade_id": "x", "gross_pnl_inr": "NaN", "costs_inr": "0.00"}],
    [{"trade_id": "x", "gross_pnl_inr": "1.001", "costs_inr": "0.00"}],
    [{"trade_id": "x", "gross_pnl_inr": "1.00", "costs_inr": "-1.00"}],
    [
        {"trade_id": "x", "gross_pnl_inr": "1.00", "costs_inr": "0.00"},
        {"trade_id": "x", "gross_pnl_inr": "2.00", "costs_inr": "0.00"},
    ],
])
def test_rejects_empty_nonfinite_fractional_cost_or_duplicate_ledger(trades) -> None:
    with pytest.raises(BacktestVerificationError):
        recompute_metrics(trades)


def test_profit_factor_is_null_without_a_losing_trade() -> None:
    trades = [{"trade_id": "x", "gross_pnl_inr": "10.00", "costs_inr": "0.00"}]
    assert recompute_metrics(trades)["profit_factor"] is None


def test_cli_refuses_to_overwrite_submission(tmp_path: Path) -> None:
    from financial_brain.cli import main

    source = tmp_path / "submission.json"
    source.write_text(json.dumps(_submission()), encoding="utf-8")
    import sys

    original = sys.argv
    try:
        assert main(["verify-backtest-output", str(source), "--output", str(source)]) == 2
    finally:
        sys.argv = original
