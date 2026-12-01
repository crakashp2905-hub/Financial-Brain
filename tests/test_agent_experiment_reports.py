from datetime import datetime, timedelta, timezone
import json

import pytest

from financial_brain.agents.contracts import EvidenceRef
from financial_brain.agents.reports import (
    ExperimentReport,
    ExperimentReportError,
    ValidationEvidence,
)

NOW = datetime(2026, 11, 29, 10, tzinfo=timezone.utc)
H = "a" * 64


def report(**changes):
    values = {
        "experiment_id": "exp-2026-11-29-001",
        "trial_id": "trial-1",
        "family_id": "intraday_momentum",
        "instrument_universe": ("NSE:INFY", "NSE:RELIANCE"),
        "horizon": "intraday_15m",
        "verdict": "INCONCLUSIVE",
        "gross_expected_edge_bps": 18.0,
        "expected_cost_bps": 7.0,
        "net_expected_edge_bps": 11.0,
        "uncertainty_bps": 13.0,
        "capacity_inr": 500_000.0,
        "risk_budget_inr": 5_000.0,
        "effective_sample_size": 42.0,
        "rationale": "The estimated edge remains positive after modeled costs, but uncertainty exceeds the net estimate.",
        "limitations": ("Forward observation is not yet complete.",),
        "provenance": (EvidenceRef("evaluation-run", H, NOW, "research-archive"),),
        "validation_evidence": (ValidationEvidence(
            "schema-validation", True, EvidenceRef("ci-run", "b" * 64, NOW, "ci")),),
        "available_at_utc": NOW,
    }
    values.update(changes)
    return ExperimentReport(**values)


def test_machine_report_and_human_rationale_share_economic_result_without_test_count_claims():
    item = report()
    machine = json.loads(item.to_json())
    rationale = item.render_rationale()
    assert machine["schema"] == "fb.experiment-report.v1"
    assert machine["net_expected_edge_bps"] == 11.0
    assert machine["validation_evidence"][0]["passed"] is True
    assert "test_count" not in machine
    assert "11.00 bps" in rationale
    assert "ENGINEERING VALIDATION (NOT PERFORMANCE EVIDENCE)" in rationale.upper()
    assert "uncertainty exceeds the net estimate" in rationale


@pytest.mark.parametrize("kwargs", [
    {"net_expected_edge_bps": 12.0},
    {"expected_cost_bps": -1.0},
    {"uncertainty_bps": float("nan")},
    {"effective_sample_size": -1},
    {"provenance": ()},
    {"rationale": " "},
])
def test_experiment_report_fails_closed_on_inconsistent_economics_or_missing_evidence(kwargs):
    with pytest.raises(ExperimentReportError):
        report(**kwargs)


def test_report_availability_cannot_precede_provenance_or_validation_evidence():
    with pytest.raises(ExperimentReportError, match="predates linked evidence"):
        report(available_at_utc=NOW - timedelta(seconds=1))


def test_report_requires_human_rationale_and_separates_validation_failures():
    item = report(validation_evidence=(ValidationEvidence(
        "leakage-check", False, EvidenceRef("check", H, NOW, "validator")),))
    rendered = item.render_rationale()
    assert "Economic rationale:" in rendered
    assert "**Engineering validation (not performance evidence):** leakage-check=FAIL" in rendered
