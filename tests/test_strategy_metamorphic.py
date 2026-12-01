from dataclasses import replace
from datetime import UTC, datetime, timedelta
import random
import statistics

import pytest

from financial_brain.research.strategy_grammar import Comparison, EventTrigger, TransformKind
from financial_brain.research.strategy_interpreter import FeaturePoint, evaluate_strategy
from financial_brain.research.strategy_grammar import StrategyGrammarError
from test_strategy_grammar import _grammar


def _points(values: tuple[float, ...]) -> tuple[FeaturePoint, ...]:
    start = datetime(2026, 1, 2, 9, 15, tzinfo=UTC)
    return tuple(FeaturePoint(value, start + timedelta(minutes=index)) for index, value in enumerate(values))


def _observable(result):
    return result.feature_values, result.entry_triggered, result.exit_triggered, result.proposed_action


def test_crossover_fires_only_when_the_feature_crosses_its_threshold():
    grammar = _grammar()
    transform = replace(grammar.feature_transforms[0], kind=TransformKind.PERCENT_CHANGE,
                        lookback_bars=1)
    cross = EventTrigger("return_5d", Comparison.CROSS_ABOVE, 0.0, 1)
    never_exit = EventTrigger("return_5d", Comparison.GT, 9.0, 1)
    grammar = replace(grammar, lookback_bars=20, feature_transforms=(transform,),
                      event_trigger=cross, entry=replace(grammar.entry, trigger=cross),
                      exit=replace(grammar.exit, trigger=never_exit))
    points = _points((100, 99, 101, 102, 101, 103))

    observed = [evaluate_strategy(grammar, {"close": points[:end]}, points[end - 1].available_at)
                for end in range(3, len(points) + 1)]

    assert [row.entry_triggered for row in observed] == [True, False, False, True]

    cross_below = replace(cross, comparison=Comparison.CROSS_BELOW)
    cross_down_grammar = replace(grammar, event_trigger=cross_below,
                                 entry=replace(grammar.entry, trigger=cross_below))
    observed_below = [evaluate_strategy(cross_down_grammar, {"close": points[:end]},
                                        points[end - 1].available_at)
                      for end in range(3, len(points) + 1)]
    assert [row.entry_triggered for row in observed_below] == [False, False, True, False]


def test_future_bar_mutation_cannot_change_an_asof_decision_and_future_rows_are_rejected():
    grammar = _grammar()
    original = _points((100, 100.5, 101, 101.5, 102, 103, 103.5, 104))
    mutated = (*original[:6], FeaturePoint(1.0, original[6].available_at),
               FeaturePoint(100_000.0, original[7].available_at))
    cutoff = original[5].available_at

    first = evaluate_strategy(grammar, {"close": original[:6]}, cutoff)
    second = evaluate_strategy(grammar, {"close": mutated[:6]}, cutoff)
    assert _observable(first) == _observable(second)
    with pytest.raises(StrategyGrammarError, match="future-available feature data"):
        evaluate_strategy(grammar, {"close": mutated}, cutoff)


def test_time_reversal_is_rejected_instead_of_silently_reordered():
    grammar = _grammar()
    points = _points((100, 101, 100.5, 102, 103, 104))
    with pytest.raises(StrategyGrammarError, match="must be ordered by availability timestamp"):
        evaluate_strategy(grammar, {"close": tuple(reversed(points))}, points[-1].available_at)


def test_renaming_and_permuting_candidate_labels_does_not_change_signal_behavior():
    grammar = _grammar()
    renamed = replace(
        grammar,
        strategy_id="renamed-candidate",
        version="88",
        event_trigger=replace(grammar.event_trigger, feature_id="feature_b"),
        feature_transforms=(replace(grammar.feature_transforms[0], output_id="feature_b",
                                     hypothesis_id="hypothesis_b"),),
        economic_hypotheses=(replace(grammar.economic_hypotheses[0], hypothesis_id="hypothesis_b"),),
        candidate_hypothesis_id="hypothesis_b",
        entry=replace(grammar.entry, trigger=replace(grammar.entry.trigger, feature_id="feature_b")),
        exit=replace(grammar.exit, trigger=replace(grammar.exit.trigger, feature_id="feature_b")),
    )
    points = _points((100, 100.5, 101, 101.5, 102, 103))

    original_result = evaluate_strategy(grammar, {"close": points}, points[-1].available_at)
    renamed_result = evaluate_strategy(renamed, {"close": points}, points[-1].available_at)

    assert original_result.entry_triggered == renamed_result.entry_triggered
    assert original_result.exit_triggered == renamed_result.exit_triggered
    assert original_result.proposed_action == renamed_result.proposed_action
    assert tuple(value for _, value in original_result.feature_values) == tuple(
        value for _, value in renamed_result.feature_values
    )


def test_lag_is_invariant_to_mutation_of_the_current_bar():
    grammar = _grammar()
    lagged = replace(grammar, feature_transforms=(replace(
        grammar.feature_transforms[0], kind=TransformKind.LAG, lookback_bars=1,
    ),))
    points = _points((100, 101, 102, 103, 104, 105))
    changed = (*points[:-1], FeaturePoint(-500.0, points[-1].available_at))

    result = evaluate_strategy(lagged, {"close": points}, points[-1].available_at)
    changed_result = evaluate_strategy(lagged, {"close": changed}, changed[-1].available_at)
    assert result.feature_values == changed_result.feature_values


def test_shuffled_labels_and_random_signs_do_not_create_a_noise_edge():
    rng = random.Random(20261130)
    count = 4096
    feature = [rng.gauss(0.0, 1.0) for _ in range(count)]
    outcomes = [rng.gauss(0.0, 0.01) for _ in range(count)]
    shuffled = outcomes[:]
    rng.shuffle(shuffled)
    random_signs = [value * (-1.0 if rng.getrandbits(1) else 1.0) for value in outcomes]

    def mean_signal_return(labels):
        return statistics.fmean(x * y for x, y in zip(feature, labels, strict=True))

    observed = (mean_signal_return(outcomes), mean_signal_return(shuffled),
                mean_signal_return(random_signs))
    assert max(abs(value) for value in observed) < 0.00035
