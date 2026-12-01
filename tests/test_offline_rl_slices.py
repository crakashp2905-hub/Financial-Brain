from __future__ import annotations

import pytest

from financial_brain.learning.offline_rl_slices import (
    OfflineRLSliceError,
    PolicyOutcomeSlice,
    summarize_policy_outcome_slices,
)


def _rows():
    return (
        PolicyOutcomeSlice("iql", "1", 0.02, "HIGH", "UP", "BANK", "HIGH", "SMALL"),
        PolicyOutcomeSlice("iql", "2", -0.01, "HIGH", "DOWN", "IT", "LOW", "LARGE"),
        PolicyOutcomeSlice("iql", "3", 0.01, "LOW", "UP", "BANK", "HIGH", "SMALL"),
        PolicyOutcomeSlice("iql", "4", None, "UNKNOWN", "FLAT", "UNKNOWN", "UNKNOWN", "UNKNOWN", "missing quote"),
    )


def test_report_covers_all_five_dimensions_and_preserves_missing_runs():
    report = summarize_policy_outcome_slices(algorithm="iql", observations=_rows())
    dimensions = {metric.dimension for metric in report.metrics}
    assert dimensions == {"volatility_regime", "market_direction", "sector", "liquidity", "capital_bucket"}
    high_vol = next(m for m in report.metrics if m.dimension == "volatility_regime" and m.category == "HIGH")
    assert (high_vol.attempted, high_vol.completed, high_vol.failed) == (2, 2, 0)
    unknown_cap = next(m for m in report.metrics if m.dimension == "capital_bucket" and m.category == "UNKNOWN")
    assert unknown_cap.mean_net_utility is None and unknown_cap.failed == 1
    assert report.research_only and not report.promotion_authorized


def test_duplicate_ids_wrong_algorithm_and_missing_category_are_rejected():
    rows = _rows()
    with pytest.raises(OfflineRLSliceError, match="unique"):
        summarize_policy_outcome_slices(algorithm="iql", observations=(rows[0], rows[0]))
    with pytest.raises(OfflineRLSliceError, match="match"):
        summarize_policy_outcome_slices(algorithm="cql", observations=rows)
    bad = PolicyOutcomeSlice("iql", "bad", 0.0, "", "UP", "BANK", "HIGH", "SMALL")
    with pytest.raises(OfflineRLSliceError, match="classified"):
        summarize_policy_outcome_slices(algorithm="iql", observations=(bad,))


def test_failed_outcomes_require_reason_and_finite_success_values():
    failed = PolicyOutcomeSlice("iql", "x", None, "LOW", "UP", "BANK", "HIGH", "SMALL")
    with pytest.raises(OfflineRLSliceError, match="reason"):
        summarize_policy_outcome_slices(algorithm="iql", observations=(failed,))
    invalid = PolicyOutcomeSlice("iql", "x", float("nan"), "LOW", "UP", "BANK", "HIGH", "SMALL")
    with pytest.raises(OfflineRLSliceError, match="finite"):
        summarize_policy_outcome_slices(algorithm="iql", observations=(invalid,))
