import json
from dataclasses import replace

import pytest

from financial_brain.research.strategy_budget import (
    SearchLimits,
    StrategyBudgetError,
    StructuralLimits,
    admit_search_candidate,
    enforce_structural_limits,
    measure_candidate_complexity,
    strategy_family_sha256,
    strategy_family_sha256_from_body,
)
from financial_brain.research.strategy_grammar import FeatureTransform, StrategyGrammarError, TransformKind
from financial_brain.research.strategy_interpreter import FeaturePoint, evaluate_strategy
from financial_brain.research.strategy_identity import semantic_strategy_sha256
from test_strategy_grammar import _grammar
from datetime import UTC, datetime, timedelta


def _deep_grammar(depth: int):
    grammar = _grammar()
    transforms = [FeatureTransform(f"node_{index}", TransformKind.IDENTITY,
                                   "close" if index == 0 else f"node_{index - 1}",
                                   1, "delayed-price-discovery") for index in range(depth)]
    target = f"node_{depth - 1}"
    entry = replace(grammar.entry, trigger=replace(grammar.entry.trigger, feature_id=target))
    exit_rule = replace(grammar.exit, trigger=replace(grammar.exit.trigger, feature_id=target))
    return replace(grammar, feature_transforms=tuple(transforms), event_trigger=replace(
        grammar.event_trigger, feature_id=target), entry=entry, exit=exit_rule)


def _search_limits(**changes):
    values = {"max_population_size": 16, "max_generation_size": 8,
              "max_mutations_per_parent": 2, "max_total_evaluations": 100,
              "maximum_portfolio_turnover_fraction_per_session": 0.5}
    values.update(changes)
    return SearchLimits(**values)


def test_candidate_complexity_is_measured_and_default_interpreter_caps_graph_depth():
    grammar = _deep_grammar(4)
    measured = measure_candidate_complexity(grammar)
    assert measured.transform_count == 4
    assert measured.logic_depth == 4
    assert measured.total_lookback_work == 4
    assert enforce_structural_limits(grammar) == measured

    too_deep = _deep_grammar(17)
    with pytest.raises(StrategyBudgetError, match="logic depth limit"):
        enforce_structural_limits(too_deep)
    points = tuple(FeaturePoint(100 + i, datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=i))
                   for i in range(5))
    with pytest.raises(StrategyBudgetError, match="logic depth limit"):
        evaluate_strategy(too_deep, {"close": points}, points[-1].available_at)


def test_candidate_cycles_are_rejected_before_interpretation():
    grammar = _deep_grammar(2)
    cyclic = replace(grammar, feature_transforms=(
        replace(grammar.feature_transforms[0], source_feature="node_1"),
        replace(grammar.feature_transforms[1], source_feature="node_0"),
    ))
    with pytest.raises(StrategyBudgetError, match="contains a cycle"):
        measure_candidate_complexity(cyclic)
    points = tuple(FeaturePoint(100 + i, datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=i))
                   for i in range(5))
    with pytest.raises(StrategyGrammarError, match="contains a cycle"):
        evaluate_strategy(cyclic, {"close": points}, points[-1].available_at)


def test_search_admission_binds_structural_trial_and_portfolio_turnover_budgets():
    grammar = _grammar()
    renamed = replace(grammar, strategy_id="presentation-only-rename", version="new-label")
    assert strategy_family_sha256(renamed) == strategy_family_sha256(grammar)
    other_mechanism = replace(grammar, economic_hypotheses=(
        replace(grammar.economic_hypotheses[0], mechanism_statement="A distinct market mechanism."),
    ))
    assert strategy_family_sha256(other_mechanism) != strategy_family_sha256(grammar)
    receipt = admit_search_candidate(
        grammar, _search_limits(), generation_size=8, population_size=16,
        mutations_for_parent=2, evaluations_to_date=60,
        planned_portfolio_turnover_fraction=0.45,
    )
    assert receipt.semantic_trial_sha256 == semantic_strategy_sha256(grammar)
    assert receipt.body()["candidate_evaluation_charge"] == 40
    assert len(strategy_family_sha256(grammar)) == 64
    assert strategy_family_sha256_from_body(json.loads(grammar.canonical_json())) == strategy_family_sha256(grammar)
    assert receipt.complexity == measure_candidate_complexity(grammar)
    assert len(receipt.receipt_sha256) == 64

    with pytest.raises(StrategyBudgetError, match="portfolio turnover budget"):
        admit_search_candidate(grammar, _search_limits(), generation_size=1, population_size=1,
                               mutations_for_parent=0, evaluations_to_date=0,
                               planned_portfolio_turnover_fraction=0.51)
    with pytest.raises(StrategyBudgetError, match="generation exceeds"):
        admit_search_candidate(grammar, _search_limits(), generation_size=9, population_size=1,
                               mutations_for_parent=0, evaluations_to_date=0,
                               planned_portfolio_turnover_fraction=0.1)
    with pytest.raises(StrategyBudgetError, match="population exceeds"):
        admit_search_candidate(grammar, _search_limits(), generation_size=1, population_size=17,
                               mutations_for_parent=0, evaluations_to_date=0,
                               planned_portfolio_turnover_fraction=0.1)
    with pytest.raises(StrategyBudgetError, match="mutation count"):
        admit_search_candidate(grammar, _search_limits(), generation_size=1, population_size=1,
                               mutations_for_parent=3, evaluations_to_date=0,
                               planned_portfolio_turnover_fraction=0.1)
    with pytest.raises(StrategyBudgetError, match="total evaluation budget"):
        admit_search_candidate(grammar, _search_limits(), generation_size=1, population_size=1,
                               mutations_for_parent=0, evaluations_to_date=100,
                               planned_portfolio_turnover_fraction=0.1)
    with pytest.raises(StrategyBudgetError, match="family candidate budget"):
        admit_search_candidate(grammar, _search_limits(max_candidates_per_family=5),
                               generation_size=1, population_size=1, mutations_for_parent=0,
                               evaluations_to_date=5, planned_portfolio_turnover_fraction=0.1)


def test_search_turnover_limit_is_mandatory_and_numeric_budgets_fail_closed():
    with pytest.raises(StrategyBudgetError, match="turnover limit"):
        SearchLimits(1, 1, 1, 1, 0.0)
    with pytest.raises(StrategyBudgetError, match="positive integer"):
        StructuralLimits(max_logic_depth=0)
    with pytest.raises(StrategyBudgetError, match="finite and non-negative"):
        admit_search_candidate(_grammar(), _search_limits(), generation_size=1, population_size=1,
                               mutations_for_parent=0, evaluations_to_date=0,
                               planned_portfolio_turnover_fraction=float("nan"))
