from __future__ import annotations

import pytest

from financial_brain.learning.offline_rl_seeded_periods import (
    OfflineRLPeriodPlan,
    PeriodOutcome,
    SeededPeriodError,
    summarize_seeded_periods,
)


def _plan():
    return OfflineRLPeriodPlan.create(
        algorithms=("iql", "behavior"), seeds=(3, 19, 41),
        periods=(("bull", "a" * 64), ("bear", "b" * 64), ("sideways", "c" * 64)),
        frozen_at_utc="2026-11-30T12:00:00Z",
    )


def _outcomes():
    plan = _plan()
    rows = []
    for algorithm in plan.algorithms:
        for seed in plan.seeds:
            for period, _ in plan.periods:
                value = {"bull": 0.05, "bear": -0.02, "sideways": 0.01}[period]
                if algorithm == "behavior":
                    value += 0.001
                value += (seed % 7) / 10000
                rows.append(PeriodOutcome(algorithm, seed, period, value))
    return tuple(rows)


def test_independent_seed_period_matrix_reports_each_period_and_worst_case():
    report = summarize_seeded_periods(_plan(), _outcomes())
    assert len(report.results) == 2
    iql = report.results[0]
    assert iql.per_period_mean["bear"] == pytest.approx(-0.019533333333333333)
    assert iql.worst_period_mean == pytest.approx(-0.019533333333333333)
    assert iql.completed_cells == 9 and iql.failed_cells == 0
    assert report.research_only and not report.promotion_authorized


def test_a_failed_seed_invalidates_that_period_mean_and_worst_period_summary():
    outcomes = list(_outcomes())
    outcomes[0] = PeriodOutcome("iql", 3, "bull", None, "optimizer divergence")
    report = summarize_seeded_periods(_plan(), tuple(outcomes))
    iql = report.results[0]
    assert iql.per_period_mean["bull"] is None
    assert iql.worst_period_mean is None
    assert iql.failed_cells == 1


def test_missing_duplicate_and_unregistered_cells_are_rejected():
    plan, rows = _plan(), _outcomes()
    with pytest.raises(SeededPeriodError, match="every algorithm"):
        summarize_seeded_periods(plan, rows[:-1])
    with pytest.raises(SeededPeriodError, match="duplicate"):
        summarize_seeded_periods(plan, rows + (rows[0],))
    altered = (PeriodOutcome("other", 3, "bull", 0.0),)
    with pytest.raises(SeededPeriodError, match="outside"):
        summarize_seeded_periods(plan, altered)


@pytest.mark.parametrize("field,value", [
    ("algorithms", ("iql",)), ("seeds", (7,)),
    ("periods", (("one", "a" * 64),)),
])
def test_plan_requires_multiple_independent_algorithms_seeds_and_periods(field, value):
    args = {"algorithms": ("iql", "bc"), "seeds": (1, 2),
            "periods": (("p1", "a" * 64), ("p2", "b" * 64)),
            "frozen_at_utc": "2026-11-30T12:00:00Z"}
    args[field] = value
    with pytest.raises(SeededPeriodError):
        OfflineRLPeriodPlan.create(**args)
