from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from financial_brain.research.strategy_grammar import (
    StrategyGrammarError,
    TransformKind,
)
from financial_brain.research.strategy_interpreter import (
    CrossSectionObservation,
    EvaluationContext,
    FeaturePoint,
    evaluate_strategy,
)
from test_strategy_grammar import _grammar


def _points(values: tuple[float, ...], start: datetime | None = None) -> tuple[FeaturePoint, ...]:
    origin = start or datetime(2026, 1, 1, tzinfo=UTC)
    return tuple(FeaturePoint(value, origin + timedelta(minutes=i)) for i, value in enumerate(values))


def test_interpreter_emits_deterministic_masked_intent_without_mutating_inputs():
    grammar = _grammar()
    inputs = {"close": _points((100, 100.5, 101, 101.5, 102, 103))}
    before = inputs["close"]
    cutoff = before[-1].available_at

    result = evaluate_strategy(grammar, inputs, cutoff)
    repeated = evaluate_strategy(grammar, inputs, cutoff)

    assert result.entry_triggered
    assert result.proposed_action.value == "BUY"
    assert result.sha256 == repeated.sha256
    assert inputs["close"] is before
    assert len(result.sha256) == 64


def test_interpreter_rejects_future_data_and_oversized_work():
    grammar = _grammar()
    points = _points((100, 101, 102, 103, 104, 105))
    with pytest.raises(StrategyGrammarError, match="Future-available|future-available"):
        evaluate_strategy(grammar, {"close": points}, points[-2].available_at)

    too_wide = replace(grammar, lookback_bars=3_000)
    with pytest.raises(StrategyGrammarError, match="lookback exceeds interpreter bound"):
        evaluate_strategy(too_wide, {"close": points}, points[-1].available_at)


def test_interpreter_never_executes_feature_names_or_unsupported_primitives():
    grammar = _grammar()
    transform = replace(grammar.feature_transforms[0], source_feature="__import__('os').system('whoami')")
    malicious_name = replace(grammar, feature_transforms=(transform,))
    cutoff = datetime(2026, 1, 1, tzinfo=UTC)
    with pytest.raises(StrategyGrammarError, match="missing or cyclic"):
        evaluate_strategy(malicious_name, {}, cutoff)

    unsupported = replace(
        grammar,
        feature_transforms=(replace(grammar.feature_transforms[0], kind=TransformKind.SECTOR_NEUTRALIZE),),
    )
    with pytest.raises(StrategyGrammarError, match="aligned typed evaluation context"):
        evaluate_strategy(unsupported, {"close": _points((100, 101, 102, 103, 104, 105))},
                          datetime(2026, 1, 1, 0, 5, tzinfo=UTC))


def test_interpreter_fails_closed_on_out_of_order_or_non_numeric_input():
    grammar = _grammar()
    points = _points((100, 101, 102, 103, 104, 105))
    with pytest.raises(StrategyGrammarError, match="ordered"):
        evaluate_strategy(grammar, {"close": (points[1], points[0], *points[2:])}, points[-1].available_at)
    with pytest.raises(StrategyGrammarError, match="finite numbers"):
        FeaturePoint(float("nan"), points[0].available_at)


def test_rolling_rank_and_decile_are_bounded_time_series_primitives():
    grammar = _grammar()
    points = _points((1, 2, 3, 4, 5, 6))
    for kind, expected in ((TransformKind.ROLLING_RANK, 0.9), (TransformKind.DECILE, 9.0)):
        candidate = replace(grammar, feature_transforms=(replace(grammar.feature_transforms[0], kind=kind),))
        result = evaluate_strategy(candidate, {"close": points}, points[-1].available_at)
        assert dict(result.feature_values)["return_5d"] == expected


def test_lag_and_realized_volatility_have_explicit_window_semantics():
    grammar = _grammar()
    points = _points((100, 101, 99, 102, 100, 105))
    lagged = replace(grammar, feature_transforms=(replace(grammar.feature_transforms[0], kind=TransformKind.LAG),))
    lag_result = evaluate_strategy(lagged, {"close": points}, points[-1].available_at)
    assert dict(lag_result.feature_values)["return_5d"] == 100

    volatility = replace(grammar, feature_transforms=(replace(
        grammar.feature_transforms[0], kind=TransformKind.REALIZED_VOLATILITY,
    ),))
    vol_result = evaluate_strategy(volatility, {"close": points}, points[-1].available_at)
    assert dict(vol_result.feature_values)["return_5d"] > 0


def test_relative_strength_requires_aligned_benchmark_and_uses_declared_lookback():
    grammar = _grammar()
    points = _points((100, 101, 102, 103, 104, 105))
    benchmark = _points((100, 100.1, 100.2, 100.3, 100.4, 100.5))
    candidate = replace(grammar, feature_transforms=(replace(
        grammar.feature_transforms[0], kind=TransformKind.RELATIVE_STRENGTH,
    ),))
    context = EvaluationContext("NSE:TEST", timedelta(minutes=1), {"return_5d": benchmark}, {}, {})

    result = evaluate_strategy(candidate, {"close": points}, points[-1].available_at, context)

    assert result.entry_triggered
    assert dict(result.feature_values)["return_5d"] == pytest.approx(0.05 - 0.005)


def test_sector_neutralization_and_group_rank_use_only_as_of_group_members():
    grammar = _grammar()
    points = _points((100, 101, 102, 103, 104, 105))
    frames = tuple(
        (
            CrossSectionObservation("NSE:TEST", "BANKS", point.value, point.available_at),
            CrossSectionObservation("NSE:PEER", "BANKS", point.value - 2, point.available_at),
            CrossSectionObservation("NSE:OTHER", "IT", point.value + 20, point.available_at),
        )
        for point in points
    )
    for kind, expected in ((TransformKind.SECTOR_NEUTRALIZE, 1.0),
                           (TransformKind.CROSS_SECTIONAL_GROUP, 0.75)):
        candidate = replace(grammar, feature_transforms=(replace(grammar.feature_transforms[0], kind=kind),))
        context = EvaluationContext("NSE:TEST", timedelta(minutes=1), {}, {"return_5d": frames}, {})
        result = evaluate_strategy(candidate, {"close": points}, points[-1].available_at, context)
        assert dict(result.feature_values)["return_5d"] == pytest.approx(expected)

    future_frame = tuple(
        CrossSectionObservation("NSE:TEST", "BANKS", point.value, point.available_at + timedelta(minutes=1))
        for point in points
    )
    candidate = replace(grammar, feature_transforms=(replace(
        grammar.feature_transforms[0], kind=TransformKind.CROSS_SECTIONAL_GROUP,
    ),))
    future_context = EvaluationContext("NSE:TEST", timedelta(minutes=1), {},
                                       {"return_5d": tuple((row,) for row in future_frame)}, {})
    with pytest.raises(StrategyGrammarError, match="future-available cross-sectional"):
        evaluate_strategy(candidate, {"close": points}, points[-1].available_at, future_context)


def test_event_age_is_as_of_and_missing_or_future_event_clock_is_rejected():
    grammar = _grammar()
    points = _points((100, 101, 102, 103, 104, 105))
    events = tuple(point.available_at - timedelta(minutes=2) for point in points)
    candidate = replace(grammar, feature_transforms=(replace(
        grammar.feature_transforms[0], kind=TransformKind.EVENT_AGE,
    ),))
    context = EvaluationContext("NSE:TEST", timedelta(minutes=1), {}, {}, {"return_5d": events})
    result = evaluate_strategy(candidate, {"close": points}, points[-1].available_at, context)
    assert dict(result.feature_values)["return_5d"] == 2

    future = (*events[:-1], points[-1].available_at + timedelta(minutes=1))
    bad_context = replace(context, event_times={"return_5d": future})
    with pytest.raises(StrategyGrammarError, match="available by its source point"):
        evaluate_strategy(candidate, {"close": points}, points[-1].available_at, bad_context)
