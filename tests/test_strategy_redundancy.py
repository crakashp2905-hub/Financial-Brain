from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from financial_brain.research.strategy_grammar import PredictedDirection
from financial_brain.research.strategy_interpreter import FeaturePoint
from financial_brain.research.strategy_redundancy import (
    FeatureSeries,
    RedundancyAnalysisError,
    analyze_strategy_redundancy,
)
from test_strategy_grammar import _grammar


def _two_idea_grammar():
    grammar = _grammar()
    primary = grammar.economic_hypotheses[0]
    secondary = replace(primary, hypothesis_id="slow-momentum", predicted_direction=PredictedDirection.UP)
    second_transform = replace(grammar.feature_transforms[0], output_id="return_10d",
                               lookback_bars=10, hypothesis_id=secondary.hypothesis_id)
    return replace(grammar, economic_hypotheses=(primary, secondary),
                   feature_transforms=(grammar.feature_transforms[0], second_transform))


def _series(feature_id, values, *, start=None, source_sha="a" * 64):
    origin = start or datetime(2026, 1, 2, 9, 15, tzinfo=UTC)
    points = tuple(FeaturePoint(value, origin + timedelta(minutes=i)) for i, value in enumerate(values))
    return FeatureSeries(feature_id, points, source_sha)


def test_correlated_momentum_filters_are_flagged_and_ideas_are_not_double_counted():
    grammar = _two_idea_grammar()
    fast = tuple(float(i) for i in range(20))
    slow = tuple(float(i * 2) + (0.01 if i % 2 else 0.0) for i in range(20))
    histories = (_series("return_5d", fast), _series("return_10d", slow, source_sha="b" * 64))

    report = analyze_strategy_redundancy(
        grammar, histories, decision_at=histories[0].points[-1].available_at,
        correlation_threshold=0.99, minimum_observations=10,
    )

    assert report.coverage_complete
    assert report.declared_idea_count == 2
    assert report.effective_idea_count == 1
    assert report.has_invalid_redundancy
    assert report.redundant_filter_pairs == (("return_10d", "return_5d"),)
    assert report.correlations[0].correlation is not None and report.correlations[0].correlation > 0.99
    assert report.verify_hash()


def test_missing_or_insufficient_feature_history_does_not_infer_redundancy():
    grammar = _two_idea_grammar()
    available = _series("return_5d", tuple(float(i) for i in range(12)))

    report = analyze_strategy_redundancy(
        grammar, (available,), decision_at=available.points[-1].available_at,
        correlation_threshold=0.95, minimum_observations=10,
    )

    assert not report.coverage_complete
    assert report.uncovered_feature_ids == ("return_10d", "return_5d")
    assert report.declared_idea_count == report.effective_idea_count == 2
    assert not report.has_invalid_redundancy

    offset = _series("return_10d", tuple(float(i) for i in range(12)),
                     start=available.points[0].available_at + timedelta(seconds=30),
                     source_sha="b" * 64)
    insufficient_overlap = analyze_strategy_redundancy(
        grammar, (available, offset), decision_at=offset.points[-1].available_at,
        correlation_threshold=0.95, minimum_observations=10,
    )
    assert not insufficient_overlap.coverage_complete
    assert insufficient_overlap.uncovered_feature_ids == ("return_10d", "return_5d")
    assert insufficient_overlap.effective_idea_count == 2


def test_uncorrelated_filters_remain_separate_economic_ideas():
    grammar = _two_idea_grammar()
    times = datetime(2026, 1, 2, 9, 15, tzinfo=UTC)
    left_values = tuple(float(i) for i in range(20))
    right_values = tuple(float((-1) ** i) for i in range(20))
    histories = (_series("return_5d", left_values, start=times),
                 _series("return_10d", right_values, start=times, source_sha="b" * 64))

    report = analyze_strategy_redundancy(
        grammar, histories, decision_at=histories[0].points[-1].available_at,
        correlation_threshold=0.99, minimum_observations=10,
    )

    assert report.coverage_complete
    assert report.effective_idea_count == 2
    assert not report.has_invalid_redundancy


def test_future_rows_duplicate_ids_and_invalid_thresholds_fail_closed():
    grammar = _two_idea_grammar()
    now = datetime(2026, 1, 2, 9, 15, tzinfo=UTC)
    left = _series("return_5d", (1, 2, 3, 4), start=now)
    future = FeatureSeries("return_10d", tuple(FeaturePoint(value, now + timedelta(minutes=index + 1))
                                                for index, value in enumerate((1, 2, 3, 4))), "b" * 64)
    with pytest.raises(RedundancyAnalysisError, match="future-available"):
        analyze_strategy_redundancy(grammar, (left, future), decision_at=now + timedelta(minutes=3),
                                    correlation_threshold=0.9, minimum_observations=3)
    with pytest.raises(RedundancyAnalysisError, match="unique"):
        analyze_strategy_redundancy(grammar, (left, left), decision_at=left.points[-1].available_at,
                                    correlation_threshold=0.9, minimum_observations=3)
    with pytest.raises(RedundancyAnalysisError, match="threshold"):
        analyze_strategy_redundancy(grammar, (left,), decision_at=left.points[-1].available_at,
                                    correlation_threshold=0.0, minimum_observations=3)
