from decimal import Decimal

import pytest

from financial_brain.learning.cost_dominance import (
    CostDominanceError, CostOutcome, CostPatternClass, compare_zero_cost_upper_bound,
)


HASH_A, HASH_B, HASH_C, HASH_D, HASH_E = ("a" * 64, "b" * 64, "c" * 64,
                                           "d" * 64, "e" * 64)


def outcome(episode, pattern, gross, cost, *, candidate=HASH_A, cohort=HASH_B,
            schedule=HASH_C):
    return CostOutcome(episode, pattern, Decimal(str(gross)), Decimal(str(cost)),
                       candidate, cohort, schedule, HASH_D, HASH_E)


def test_classifies_positive_gross_pattern_as_cost_dominated_after_base_cost():
    rows = tuple(outcome(f"ep-{index}", "fast-turnover", 5, 7) for index in range(3))
    report = compare_zero_cost_upper_bound(rows, minimum_episodes=3)
    pattern, = report.patterns
    assert pattern.mean_zero_cost_upper_bound_bps == Decimal(5)
    assert pattern.mean_base_cost_bps == Decimal(7)
    assert pattern.mean_after_cost_return_bps == Decimal(-2)
    assert pattern.cost_dominated_fraction == Decimal(1)
    assert pattern.classification is CostPatternClass.COST_DOMINATED
    assert len(report.report_sha256) == 64


def test_classifies_after_cost_survival_and_no_gross_advantage_separately():
    rows = tuple(outcome(f"positive-{i}", "slow", 8, 2) for i in range(2)) + tuple(
        outcome(f"negative-{i}", "weak", -1, 2) for i in range(2)
    )
    report = compare_zero_cost_upper_bound(rows, minimum_episodes=2)
    by_pattern = {row.pattern_id: row for row in report.patterns}
    assert by_pattern["slow"].classification is CostPatternClass.AFTER_COST_SURVIVES
    assert by_pattern["weak"].classification is CostPatternClass.NO_GROSS_ADVANTAGE


def test_marks_patterns_below_frozen_support_threshold_inconclusive():
    report = compare_zero_cost_upper_bound(
        (outcome("one", "thin", 20, 0),), minimum_episodes=20,
    )
    assert report.patterns[0].classification is CostPatternClass.INSUFFICIENT_SAMPLE


def test_paired_cost_report_rejects_mixed_candidate_cohort_and_cost_schedule():
    with pytest.raises(CostDominanceError, match="candidate, cohort"):
        compare_zero_cost_upper_bound((outcome("a", "p", 4, 1),
                                       outcome("b", "p", 4, 1, schedule=HASH_E)))


def test_paired_cost_report_rejects_duplicate_episodes_and_invalid_receipt_hashes():
    row = outcome("same", "p", 4, 1)
    with pytest.raises(CostDominanceError, match="unique"):
        compare_zero_cost_upper_bound((row, row))
    with pytest.raises(CostDominanceError, match="SHA-256"):
        CostOutcome("x", "p", Decimal(2), Decimal(1), HASH_A, HASH_B,
                    HASH_C, HASH_D, "not-a-receipt")
