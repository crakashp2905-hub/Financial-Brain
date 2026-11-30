from dataclasses import replace

import pytest

from financial_brain.research.strategy_grammar import (
    Comparison,
    EntryRule,
    EventTrigger,
    ExitRule,
    FeatureTransform,
    OrderAction,
    StrategyGrammarError,
    TransformKind,
)
from financial_brain.research.strategy_identity import semantic_strategy_json, semantic_strategy_sha256
from test_strategy_grammar import _grammar


def _graph(grammar, *, first_output: str, second_output: str, reverse: bool = False):
    hypothesis = grammar.economic_hypotheses[0]
    first = FeatureTransform(first_output, TransformKind.PERCENT_CHANGE, "close", 5,
                             hypothesis.hypothesis_id, (("window", 5), ("scale", 1)))
    second = FeatureTransform(second_output, TransformKind.ROLLING_RANK, first_output, 3,
                              hypothesis.hypothesis_id, (("tie_method", 1),))
    features = (second, first) if reverse else (first, second)
    trigger = EventTrigger(second_output, Comparison.GT, 0.8, 3)
    exit_trigger = EventTrigger(second_output, Comparison.LT, 0.2, 3)
    return replace(
        grammar,
        event_trigger=trigger,
        feature_transforms=features,
        entry=EntryRule(trigger, OrderAction.BUY),
        exit=ExitRule(exit_trigger, 10, OrderAction.SELL),
    )


def test_semantic_identity_ignores_aliases_declaration_order_and_presentation_metadata():
    grammar = _grammar()
    scope = replace(grammar.instrument_scope, venues=("NSE", "BSE"))
    original = replace(_graph(grammar, first_output="return", second_output="rank"),
                       instrument_scope=scope)

    renamed_hypothesis = replace(grammar.economic_hypotheses[0], hypothesis_id="hypothesis-alias")
    renamed_seed = replace(
        grammar,
        economic_hypotheses=(renamed_hypothesis,),
        candidate_hypothesis_id="hypothesis-alias",
        feature_transforms=tuple(replace(row, hypothesis_id="hypothesis-alias")
                                 for row in grammar.feature_transforms),
    )
    renamed_grammar = replace(
        _graph(renamed_seed, first_output="x", second_output="y", reverse=True),
        strategy_id="completely-different-label",
        version="99",
        instrument_scope=replace(grammar.instrument_scope, venues=("BSE", "NSE")),
    )
    renamed_grammar = replace(
        renamed_grammar,
        feature_transforms=tuple(replace(row, parameters=tuple(reversed(row.parameters)))
                                 for row in renamed_grammar.feature_transforms),
    )

    assert original.sha256() != renamed_grammar.sha256()
    assert semantic_strategy_sha256(original) == semantic_strategy_sha256(renamed_grammar)
    assert semantic_strategy_json(original) == semantic_strategy_json(renamed_grammar)
    altered_rationale = replace(
        original,
        economic_hypotheses=(replace(original.economic_hypotheses[0],
                                     mechanism_statement="An alternate rationale."),),
    )
    assert semantic_strategy_sha256(altered_rationale) == semantic_strategy_sha256(original)


def test_semantic_identity_changes_for_behavioral_changes_and_ignores_dead_declarations():
    grammar = _grammar()
    baseline = semantic_strategy_sha256(grammar)
    changed_threshold = replace(grammar, entry=EntryRule(
        EventTrigger("return_5d", Comparison.GT, 0.03, 5), OrderAction.BUY,
    ))
    assert semantic_strategy_sha256(changed_threshold) != baseline
    changed_source_identity = replace(
        grammar,
        feature_transforms=(replace(grammar.feature_transforms[0], source_feature=" close "),),
    )
    assert semantic_strategy_sha256(changed_source_identity) != baseline

    unused = FeatureTransform("unused", TransformKind.LAG, "volume", 2,
                              "delayed-price-discovery")
    assert semantic_strategy_sha256(replace(grammar, feature_transforms=(*grammar.feature_transforms, unused))) == baseline


def test_semantic_identity_rejects_cyclic_transform_graphs():
    grammar = _grammar()
    hypothesis_id = grammar.candidate_hypothesis_id
    cycle = (
        FeatureTransform("a", TransformKind.IDENTITY, "b", 1, hypothesis_id),
        FeatureTransform("b", TransformKind.IDENTITY, "a", 1, hypothesis_id),
    )
    trigger = EventTrigger("a", Comparison.GT, 0, 1)
    cyclic = replace(grammar, feature_transforms=cycle, event_trigger=trigger,
                     entry=EntryRule(trigger, OrderAction.BUY),
                     exit=ExitRule(EventTrigger("a", Comparison.LT, 0, 1), 10, OrderAction.SELL))

    with pytest.raises(StrategyGrammarError, match="cyclic transform dependencies"):
        semantic_strategy_sha256(cyclic)


def test_semantic_identity_algebraically_flattens_consecutive_lags():
    grammar = _grammar()
    hypothesis_id = grammar.candidate_hypothesis_id
    chained = (
        FeatureTransform("lag_two", TransformKind.LAG, "close", 2, hypothesis_id),
        FeatureTransform("lag_five", TransformKind.LAG, "lag_two", 3, hypothesis_id),
    )
    direct = (FeatureTransform("lag_merged", TransformKind.LAG, "close", 5, hypothesis_id),)

    def candidate(transforms, target):
        trigger = EventTrigger(target, Comparison.GT, 0, 1)
        return replace(grammar, feature_transforms=transforms, event_trigger=trigger,
                       entry=EntryRule(trigger, OrderAction.BUY),
                       exit=ExitRule(EventTrigger(target, Comparison.LT, 0, 1), 10, OrderAction.SELL))

    assert semantic_strategy_sha256(candidate(chained, "lag_five")) == semantic_strategy_sha256(
        candidate(direct, "lag_merged")
    )
