from dataclasses import replace

import pytest

from financial_brain.research.strategy_grammar import (
    Comparison,
    EconomicHypothesis,
    EconomicHypothesisCategory,
    EntryRule,
    EventTrigger,
    ExitRule,
    FeatureTransform,
    InstrumentClass,
    InstrumentScope,
    OrderAction,
    PredictedDirection,
    StrategyGrammar,
    StrategyGrammarError,
    TransformKind,
)


def _grammar() -> StrategyGrammar:
    trigger = EventTrigger("return_5d", Comparison.GT, 0.02, 5)
    hypothesis = EconomicHypothesis(
        "delayed-price-discovery", EconomicHypothesisCategory.BEHAVIORAL_DELAY,
        "Investors adjust gradually to recent information, allowing short-horizon continuation.",
        PredictedDirection.UP, 5, "rapid reversal after liquidity shocks",
        "The effect disappears after conservative spread, fee, and next-bar execution costs.",
    )
    return StrategyGrammar(
        strategy_id="momentum-nse-eq-v1",
        version="1",
        instrument_scope=InstrumentScope(("NSE",), (InstrumentClass.EQUITY,)),
        event_trigger=trigger,
        lookback_bars=20,
        feature_transforms=(FeatureTransform(
            "return_5d", TransformKind.PERCENT_CHANGE, "close", 5, "delayed-price-discovery",
        ),),
        forecast_horizon_bars=5,
        economic_hypotheses=(hypothesis,),
        candidate_hypothesis_id=hypothesis.hypothesis_id,
        entry=EntryRule(trigger, OrderAction.BUY),
        exit=ExitRule(EventTrigger("return_5d", Comparison.LT, 0, 5), 10, OrderAction.SELL),
        allowed_order_actions=(OrderAction.BUY, OrderAction.SELL, OrderAction.NO_TRADE),
    )


def test_typed_strategy_grammar_covers_scope_signal_horizon_entry_exit_and_action_mask():
    grammar = _grammar()
    body = grammar.body()

    assert body["schema"] == "fb.strategy_grammar.v1"
    assert body["instrument_scope"]["venues"] == ("NSE",)
    assert body["event_trigger"]["feature_id"] == "return_5d"
    assert body["lookback_bars"] == 20
    assert body["forecast_horizon_bars"] == 5
    assert body["economic_hypotheses"][0]["category"] == EconomicHypothesisCategory.BEHAVIORAL_DELAY
    assert body["economic_hypotheses"][0]["predicted_direction"] == PredictedDirection.UP
    assert body["feature_transforms"][0]["hypothesis_id"] == "delayed-price-discovery"
    assert body["entry"]["order_action"] == OrderAction.BUY
    assert body["exit"]["order_action"] == OrderAction.SELL
    assert body["allowed_order_actions"] == (OrderAction.BUY, OrderAction.SELL, OrderAction.NO_TRADE)
    assert grammar.sha256() == replace(grammar).sha256()
    assert len(grammar.sha256()) == 64


def test_strategy_grammar_rejects_unbounded_lookbacks_and_actions_outside_mask():
    grammar = _grammar()

    with pytest.raises(StrategyGrammarError, match="lookback exceeds"):
        replace(grammar, lookback_bars=4)
    with pytest.raises(StrategyGrammarError, match="outside the strategy action mask"):
        replace(grammar, allowed_order_actions=(OrderAction.NO_TRADE,))


def test_strategy_grammar_rejects_unscoped_or_untyped_primitives():
    with pytest.raises(StrategyGrammarError, match="asset class or explicit instruments"):
        InstrumentScope(("NSE",), ())
    with pytest.raises(StrategyGrammarError, match="allow-listed primitive"):
        FeatureTransform("future", "ARBITRARY_PYTHON", "close", 1, "hypothesis")
    with pytest.raises(StrategyGrammarError, match="finite"):
        EventTrigger("close", Comparison.GT, float("nan"), 1)


def test_strategy_grammar_rejects_duplicate_transform_and_action_ids():
    grammar = _grammar()
    duplicate_transform = grammar.feature_transforms[0]

    with pytest.raises(StrategyGrammarError, match="output IDs must be unique"):
        replace(grammar, feature_transforms=(duplicate_transform, duplicate_transform))
    with pytest.raises(StrategyGrammarError, match="typed, non-empty and unique"):
        replace(grammar, allowed_order_actions=(OrderAction.BUY, OrderAction.BUY))


def test_candidate_requires_hypothesis_for_every_feature_and_matching_horizon():
    grammar = _grammar()
    transform = grammar.feature_transforms[0]

    with pytest.raises(StrategyGrammarError, match="at least one typed economic hypothesis"):
        replace(grammar, economic_hypotheses=())
    with pytest.raises(StrategyGrammarError, match="every feature must reference"):
        replace(grammar, feature_transforms=(replace(transform, hypothesis_id="unknown"),))
    with pytest.raises(StrategyGrammarError, match="horizon must match"):
        replace(grammar, forecast_horizon_bars=10)


def test_hypothesis_requires_mechanism_direction_failure_regime_and_falsifier():
    with pytest.raises(StrategyGrammarError, match="falsifying_test"):
        EconomicHypothesis(
            "hypothesis", EconomicHypothesisCategory.RISK_PREMIUM, "risk compensation",
            PredictedDirection.UP, 5, "quiet markets", "",
        )
