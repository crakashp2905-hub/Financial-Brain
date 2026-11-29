from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from financial_brain.research.strategy_grammar import (
    StrategyGrammarError,
    TransformKind,
)
from financial_brain.research.strategy_interpreter import FeaturePoint, evaluate_strategy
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
    with pytest.raises(StrategyGrammarError, match="cross-sectional/event context"):
        evaluate_strategy(unsupported, {"close": _points((100, 101, 102, 103, 104, 105))},
                          datetime(2026, 1, 1, 0, 5, tzinfo=UTC))


def test_interpreter_fails_closed_on_out_of_order_or_non_numeric_input():
    grammar = _grammar()
    points = _points((100, 101, 102, 103, 104, 105))
    with pytest.raises(StrategyGrammarError, match="ordered"):
        evaluate_strategy(grammar, {"close": (points[1], points[0], *points[2:])}, points[-1].available_at)
    with pytest.raises(StrategyGrammarError, match="finite numbers"):
        FeaturePoint(float("nan"), points[0].available_at)
