"""Keep calibrated forecast skill and cost-net trading outcomes in separate report sections."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any


class DecisionQualityReportError(ValueError):
    """Report inputs are mismatched, untraceable, or economically inconsistent."""


def _sha(value: str, label: str) -> None:
    if not isinstance(value, str) or len(value) != 64 \
            or any(character not in "0123456789abcdef" for character in value):
        raise DecisionQualityReportError(f"{label} must be lowercase SHA-256")


def _finite(value: float, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise DecisionQualityReportError(f"{label} must be finite")


@dataclass(frozen=True, slots=True)
class ConfidenceBand:
    lower: float
    estimate: float
    upper: float
    confidence: float
    method: str

    def __post_init__(self) -> None:
        for name in ("lower", "estimate", "upper", "confidence"):
            _finite(getattr(self, name), name)
        if not self.lower <= self.estimate <= self.upper:
            raise DecisionQualityReportError("confidence band must contain its estimate")
        if not 0 < self.confidence < 1 or not self.method.strip():
            raise DecisionQualityReportError("confidence level and interval method are required")

    def body(self) -> dict[str, float | str]:
        return {"lower": self.lower, "estimate": self.estimate, "upper": self.upper,
                "confidence": self.confidence, "method": self.method}


@dataclass(frozen=True, slots=True)
class ForecastQualityEvidence:
    cohort_sha256: str
    sample_count: int
    model_sha256: str
    null_model: str
    forecast_skill: float
    skill_confidence_band: ConfidenceBand
    calibration_method: str
    brier_score: float
    calibration_status: str
    evidence_sha256: str


@dataclass(frozen=True, slots=True)
class TradingOutcomeEvidence:
    cohort_sha256: str
    sample_count: int
    gross_pnl_inr: float
    total_costs_inr: float
    net_pnl_inr: float
    net_pnl_confidence_band_inr: ConfidenceBand
    max_drawdown_inr: float
    evidence_sha256: str


def build_decision_quality_report(*, forecast: ForecastQualityEvidence,
                                  trading: TradingOutcomeEvidence) -> dict[str, Any]:
    """Bind prediction and trading evidence while preserving separate units and conclusions."""
    if not isinstance(forecast, ForecastQualityEvidence) or not isinstance(trading, TradingOutcomeEvidence):
        raise DecisionQualityReportError("typed forecast and trading evidence are required")
    for digest_value, digest_label in ((forecast.cohort_sha256, "forecast cohort"),
                                       (forecast.model_sha256, "model"),
                                       (forecast.evidence_sha256, "forecast evidence"),
                                       (trading.cohort_sha256, "trading cohort"),
                                       (trading.evidence_sha256, "trading evidence")):
        _sha(digest_value, digest_label)
    if forecast.cohort_sha256 != trading.cohort_sha256:
        raise DecisionQualityReportError("forecast and trading evidence must share an exact evaluation cohort")
    if (type(forecast.sample_count) is not int or forecast.sample_count < 1
            or type(trading.sample_count) is not int or trading.sample_count != forecast.sample_count):
        raise DecisionQualityReportError("forecast and trading sample counts must match and be positive")
    _finite(forecast.forecast_skill, "forecast skill")
    _finite(forecast.brier_score, "Brier score")
    if not forecast.null_model.strip() or not forecast.calibration_method.strip() \
            or not forecast.calibration_status.strip():
        raise DecisionQualityReportError("forecast baseline, calibration method, and status are required")
    if not 0 <= forecast.brier_score <= 1:
        raise DecisionQualityReportError("Brier score must be in [0, 1]")
    for metric_label, metric_value in (("gross P&L", trading.gross_pnl_inr),
                                       ("costs", trading.total_costs_inr),
                                       ("net P&L", trading.net_pnl_inr),
                                       ("maximum drawdown", trading.max_drawdown_inr)):
        _finite(metric_value, metric_label)
    if trading.total_costs_inr < 0 or trading.max_drawdown_inr < 0:
        raise DecisionQualityReportError("total costs and drawdown must be nonnegative")
    if not math.isclose(trading.gross_pnl_inr - trading.total_costs_inr,
                        trading.net_pnl_inr, rel_tol=1e-9, abs_tol=0.01):
        raise DecisionQualityReportError("net P&L must reconcile to gross P&L less total costs")
    if not math.isclose(trading.net_pnl_confidence_band_inr.estimate, trading.net_pnl_inr,
                        rel_tol=1e-9, abs_tol=0.01):
        raise DecisionQualityReportError("net P&L confidence band must be centered on the reported net P&L")
    body = {
        "schema": "fb.decision_quality_report.v1",
        "cohort_sha256": forecast.cohort_sha256,
        "sample_count": forecast.sample_count,
        "forecast_predictive_skill": {
            "model_sha256": forecast.model_sha256,
            "reference_null": forecast.null_model,
            "skill_estimate": forecast.forecast_skill,
            "confidence_band": forecast.skill_confidence_band.body(),
            "calibration": {"method": forecast.calibration_method,
                            "brier_score": forecast.brier_score,
                            "status": forecast.calibration_status},
            "evidence_sha256": forecast.evidence_sha256,
        },
        "trading_economic_outcome": {
            "unit": "INR", "gross_pnl": trading.gross_pnl_inr,
            "total_costs": trading.total_costs_inr, "net_pnl": trading.net_pnl_inr,
            "net_pnl_confidence_band": trading.net_pnl_confidence_band_inr.body(),
            "maximum_drawdown": trading.max_drawdown_inr,
            "evidence_sha256": trading.evidence_sha256,
        },
        "interpretation": {
            "predictive_skill_and_trade_economics_are_separate": True,
            "positive_forecast_skill_does_not_imply_positive_net_pnl": True,
            "report_is_execution_authorization": False,
            "profitability_certification": False,
        },
    }
    body["report_sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return body


__all__ = ["ConfidenceBand", "DecisionQualityReportError", "ForecastQualityEvidence",
           "TradingOutcomeEvidence", "build_decision_quality_report"]
