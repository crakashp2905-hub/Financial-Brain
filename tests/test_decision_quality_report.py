from dataclasses import replace

import pytest

from financial_brain.evaluation.decision_quality_report import (
    ConfidenceBand, DecisionQualityReportError, ForecastQualityEvidence,
    TradingOutcomeEvidence, build_decision_quality_report,
)


def evidence():
    forecast = ForecastQualityEvidence(
        "a" * 64, 100, "b" * 64, "stationary-block-null", 0.08,
        ConfidenceBand(0.01, 0.08, 0.15, 0.95, "session-block-bootstrap"),
        "isotonic", 0.21, "CALIBRATED", "c" * 64,
    )
    trading = TradingOutcomeEvidence(
        "a" * 64, 100, 15_000.0, 5_000.0, 10_000.0,
        ConfidenceBand(2_000.0, 10_000.0, 18_000.0, 0.95, "session-block-bootstrap"),
        4_000.0, "d" * 64,
    )
    return forecast, trading


def test_report_keeps_forecast_skill_and_net_trading_results_separate():
    report = build_decision_quality_report(forecast=evidence()[0], trading=evidence()[1])
    assert report["forecast_predictive_skill"]["skill_estimate"] == 0.08
    assert report["forecast_predictive_skill"]["calibration"]["brier_score"] == 0.21
    assert report["trading_economic_outcome"]["net_pnl"] == 10_000
    assert report["trading_economic_outcome"]["total_costs"] == 5_000
    assert report["interpretation"]["positive_forecast_skill_does_not_imply_positive_net_pnl"]
    assert report["interpretation"]["profitability_certification"] is False


def test_report_rejects_different_cohorts_or_sample_counts():
    forecast, trading = evidence()
    with pytest.raises(DecisionQualityReportError, match="exact evaluation cohort"):
        build_decision_quality_report(forecast=forecast, trading=replace(trading, cohort_sha256="e" * 64))
    with pytest.raises(DecisionQualityReportError, match="sample counts"):
        build_decision_quality_report(forecast=forecast, trading=replace(trading, sample_count=99))


def test_report_reconciles_after_cost_pnl_and_confidence_band():
    forecast, trading = evidence()
    with pytest.raises(DecisionQualityReportError, match="gross P&L less total costs"):
        build_decision_quality_report(forecast=forecast, trading=replace(trading, net_pnl_inr=11_000))
    with pytest.raises(DecisionQualityReportError, match="centered"):
        build_decision_quality_report(
            forecast=forecast,
            trading=replace(trading, net_pnl_confidence_band_inr=ConfidenceBand(
                2_000, 9_000, 18_000, 0.95, "bootstrap")),
        )


def test_confidence_band_must_contain_estimate():
    with pytest.raises(DecisionQualityReportError, match="contain its estimate"):
        ConfidenceBand(-0.2, 0.1, 0.0, 0.95, "bootstrap")
