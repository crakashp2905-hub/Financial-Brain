from __future__ import annotations

import pytest

from financial_brain.evaluation.desk_benchmarks import (
    DeskBenchmarkError,
    DeskBenchmarkPlan,
    compare_desk_benchmark,
)


def _plan(desk: str, asset_class: str, benchmark_kind: str, return_basis: str,
          **kwargs) -> DeskBenchmarkPlan:
    return DeskBenchmarkPlan(
        desk=desk, asset_class=asset_class, horizon=kwargs.pop("horizon", "HOLD_5_SESSIONS"),
        benchmark_id=kwargs.pop("benchmark_id", "NIFTY_TRI"),
        benchmark_kind=benchmark_kind, return_basis=return_basis,
        capital_basis_inr=kwargs.pop("capital_basis_inr", 100_000),
        includes_cash_days=kwargs.pop("includes_cash_days", True), **kwargs,
    )


@pytest.mark.parametrize(("desk", "asset", "kind", "basis"), [
    ("SWING", "EQUITY", "EQUITY_TRI", "TRI_DECIMAL_RETURN"),
    ("INTRADAY", "EQUITY", "CASH_RATE", "DECIMAL_RETURN"),
    ("ETF", "ETF", "ETF_TRI", "TRI_DECIMAL_RETURN"),
    ("MUTUAL_FUND", "MUTUAL_FUND", "MF_CATEGORY_TRI", "TRI_DECIMAL_RETURN"),
])
def test_supported_desks_bind_benchmark_type_and_return_basis(desk, asset, kind, basis):
    plan = _plan(desk, asset, kind, basis)
    assert len(plan.sha256()) == 64


def test_options_require_risk_capital_comparator_on_same_risk_basis():
    plan = _plan("OPTIONS", "OPTION", "OPTION_RISK_CAPITAL", "RISK_CAPITAL_BPS",
                 strategy_risk_basis="MAX_LOSS", benchmark_risk_basis="MAX_LOSS",
                 benchmark_id="CASH_ON_MAX_LOSS")
    report = compare_desk_benchmark(
        plan=plan, strategy_session_ids=("2026-11-02", "2026-11-03"),
        strategy_returns=(8.0, -4.0), strategy_return_basis="RISK_CAPITAL_BPS",
        benchmark_session_ids=("2026-11-02", "2026-11-03"),
        benchmark_returns=(0.0, 0.0), benchmark_return_basis="RISK_CAPITAL_BPS",
        strategy_risk_basis="MAX_LOSS", benchmark_risk_basis="MAX_LOSS",
    )
    assert report["mean_active_return"] == 2.0
    assert report["risk_basis"] == "MAX_LOSS"
    assert report["profitability_claimed"] is False
    assert len(report["comparison_sha256"]) == 64

    with pytest.raises(DeskBenchmarkError, match="same explicit"):
        _plan("OPTIONS", "OPTION", "OPTION_RISK_CAPITAL", "RISK_CAPITAL_BPS",
              strategy_risk_basis="MAX_LOSS", benchmark_risk_basis="MARGIN_AT_RISK")
    with pytest.raises(DeskBenchmarkError, match="requires OPTION_RISK_CAPITAL"):
        _plan("OPTIONS", "OPTION", "EQUITY_TRI", "TRI_DECIMAL_RETURN")


def test_common_benchmark_cannot_be_used_for_incompatible_desk_or_asset():
    with pytest.raises(DeskBenchmarkError, match="no approved benchmark contract"):
        _plan("OPTIONS", "EQUITY", "EQUITY_TRI", "TRI_DECIMAL_RETURN")
    with pytest.raises(DeskBenchmarkError, match="requires CASH_RATE"):
        _plan("INTRADAY", "EQUITY", "EQUITY_TRI", "TRI_DECIMAL_RETURN")
    with pytest.raises(DeskBenchmarkError, match="cash/no-trade"):
        _plan("INTRADAY", "EQUITY", "CASH_RATE", "DECIMAL_RETURN", includes_cash_days=False)


def test_matched_benchmark_requires_same_sessions_horizon_and_return_basis():
    plan = _plan("SWING", "EQUITY", "EQUITY_TRI", "TRI_DECIMAL_RETURN", horizon="HOLD_20_SESSIONS")
    common = {
        "plan": plan,
        "strategy_session_ids": ("2026-11-02", "2026-11-03"),
        "strategy_returns": (0.01, -0.01),
        "strategy_return_basis": "TRI_DECIMAL_RETURN",
        "benchmark_session_ids": ("2026-11-02", "2026-11-03"),
        "benchmark_returns": (0.005, 0.0),
        "benchmark_return_basis": "TRI_DECIMAL_RETURN",
    }
    report = compare_desk_benchmark(**common)
    assert report["horizon"] == "HOLD_20_SESSIONS"
    assert report["mean_active_return"] == pytest.approx(-0.0025)

    with pytest.raises(DeskBenchmarkError, match="identical ordered session IDs"):
        compare_desk_benchmark(**{**common, "benchmark_session_ids": ("2026-11-02",)})
    with pytest.raises(DeskBenchmarkError, match="return bases must match"):
        compare_desk_benchmark(**{**common, "benchmark_return_basis": "RISK_CAPITAL_BPS"})
    with pytest.raises(DeskBenchmarkError, match="chronologically ordered"):
        compare_desk_benchmark(**{**common,
            "strategy_session_ids": ("2026-11-03", "2026-11-02"),
            "benchmark_session_ids": ("2026-11-03", "2026-11-02"),
        })


def test_plan_rejects_missing_benchmark_horizon_or_invalid_capital():
    with pytest.raises(DeskBenchmarkError, match="horizon is required"):
        _plan("ETF", "ETF", "ETF_TRI", "TRI_DECIMAL_RETURN", horizon=" ")
    with pytest.raises(DeskBenchmarkError, match="fixed capital basis"):
        _plan("ETF", "ETF", "ETF_TRI", "TRI_DECIMAL_RETURN", capital_basis_inr=float("nan"))
