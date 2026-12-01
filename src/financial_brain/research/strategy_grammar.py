"""Typed, serializable strategy candidate grammar; this module never executes a strategy."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from enum import StrEnum


class StrategyGrammarError(ValueError):
    """A strategy candidate is incomplete, unsupported, or internally inconsistent."""


class InstrumentClass(StrEnum):
    EQUITY = "EQUITY"
    ETF = "ETF"
    INDEX = "INDEX"
    FUTURE = "FUTURE"
    OPTION = "OPTION"


class OrderAction(StrEnum):
    NO_TRADE = "NO_TRADE"
    BUY = "BUY"
    SELL = "SELL"
    SELL_SHORT = "SELL_SHORT"
    BUY_TO_COVER = "BUY_TO_COVER"
    OPEN_LONG_OPTION = "OPEN_LONG_OPTION"
    CLOSE_LONG_OPTION = "CLOSE_LONG_OPTION"
    HOLD = "HOLD"


class Comparison(StrEnum):
    GT = "GT"
    GTE = "GTE"
    LT = "LT"
    LTE = "LTE"
    CROSS_ABOVE = "CROSS_ABOVE"
    CROSS_BELOW = "CROSS_BELOW"


class TransformKind(StrEnum):
    IDENTITY = "IDENTITY"
    LAG = "LAG"
    ROLLING_RANK = "ROLLING_RANK"
    DECILE = "DECILE"
    ZSCORE = "ZSCORE"
    PERCENT_CHANGE = "PERCENT_CHANGE"
    REALIZED_VOLATILITY = "REALIZED_VOLATILITY"
    RELATIVE_STRENGTH = "RELATIVE_STRENGTH"
    SECTOR_NEUTRALIZE = "SECTOR_NEUTRALIZE"
    EVENT_AGE = "EVENT_AGE"
    CROSS_SECTIONAL_GROUP = "CROSS_SECTIONAL_GROUP"


class EconomicHypothesisCategory(StrEnum):
    RISK_PREMIUM = "RISK_PREMIUM"
    LIQUIDITY = "LIQUIDITY"
    BEHAVIORAL_DELAY = "BEHAVIORAL_DELAY"
    STRUCTURAL_DEMAND = "STRUCTURAL_DEMAND"
    EVENT_TIMING = "EVENT_TIMING"
    MARKET_MICROSTRUCTURE = "MARKET_MICROSTRUCTURE"


class PredictedDirection(StrEnum):
    UP = "UP"
    DOWN = "DOWN"
    RELATIVE_OUTPERFORMANCE = "RELATIVE_OUTPERFORMANCE"
    CONDITIONAL = "CONDITIONAL"


def _name(value: str, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise StrategyGrammarError(f"{field} must be a non-empty identifier")


def _positive_bars(value: int, field: str) -> None:
    if type(value) is not int or not 1 <= value <= 100_000:
        raise StrategyGrammarError(f"{field} must be an integer in [1, 100000]")


@dataclass(frozen=True, slots=True)
class InstrumentScope:
    venues: tuple[str, ...]
    asset_classes: tuple[InstrumentClass, ...]
    instrument_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (not isinstance(self.venues, tuple) or not self.venues
                or any(not isinstance(venue, str) or not venue.strip() for venue in self.venues)
                or len(set(self.venues)) != len(self.venues)):
            raise StrategyGrammarError("instrument scope needs unique venues")
        if (not isinstance(self.asset_classes, tuple)
                or any(not isinstance(value, InstrumentClass) for value in self.asset_classes)
                or len(set(self.asset_classes)) != len(self.asset_classes)):
            raise StrategyGrammarError("instrument scope asset classes must be typed and unique")
        if (not isinstance(self.instrument_ids, tuple)
                or any(not isinstance(value, str) or not value.strip() for value in self.instrument_ids)
                or len(set(self.instrument_ids)) != len(self.instrument_ids)):
            raise StrategyGrammarError("instrument IDs must be unique non-empty strings")
        if not self.asset_classes and not self.instrument_ids:
            raise StrategyGrammarError("instrument scope needs an asset class or explicit instruments")


@dataclass(frozen=True, slots=True)
class EventTrigger:
    feature_id: str
    comparison: Comparison
    threshold: float
    lookback_bars: int

    def __post_init__(self) -> None:
        _name(self.feature_id, "trigger feature_id")
        if not isinstance(self.comparison, Comparison):
            raise StrategyGrammarError("trigger comparison must be a supported typed operator")
        if isinstance(self.threshold, bool) or not isinstance(self.threshold, (int, float)) or not math.isfinite(self.threshold):
            raise StrategyGrammarError("trigger threshold must be finite")
        _positive_bars(self.lookback_bars, "trigger lookback")


@dataclass(frozen=True, slots=True)
class FeatureTransform:
    output_id: str
    kind: TransformKind
    source_feature: str
    lookback_bars: int
    hypothesis_id: str
    parameters: tuple[tuple[str, float], ...] = ()

    def __post_init__(self) -> None:
        _name(self.output_id, "transform output_id")
        _name(self.source_feature, "transform source_feature")
        _name(self.hypothesis_id, "transform hypothesis_id")
        if not isinstance(self.kind, TransformKind):
            raise StrategyGrammarError("feature transform must use an allow-listed primitive")
        _positive_bars(self.lookback_bars, "transform lookback")
        if (not isinstance(self.parameters, tuple)
                or any(not isinstance(row, tuple) or len(row) != 2 for row in self.parameters)):
            raise StrategyGrammarError("transform parameters must be named numeric pairs")
        names = [row[0] for row in self.parameters]
        if any(not isinstance(name, str) or not name.strip() for name in names) or len(set(names)) != len(names):
            raise StrategyGrammarError("transform parameter names must be non-empty and unique")
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
               for _, value in self.parameters):
            raise StrategyGrammarError("transform parameters must be finite numbers")


@dataclass(frozen=True, slots=True)
class EntryRule:
    trigger: EventTrigger
    order_action: OrderAction

    def __post_init__(self) -> None:
        if not isinstance(self.trigger, EventTrigger) or not isinstance(self.order_action, OrderAction):
            raise StrategyGrammarError("entry requires a typed trigger and allowed order action")


@dataclass(frozen=True, slots=True)
class ExitRule:
    trigger: EventTrigger
    max_holding_bars: int
    order_action: OrderAction

    def __post_init__(self) -> None:
        if not isinstance(self.trigger, EventTrigger) or not isinstance(self.order_action, OrderAction):
            raise StrategyGrammarError("exit requires a typed trigger and allowed order action")
        _positive_bars(self.max_holding_bars, "maximum holding period")


@dataclass(frozen=True, slots=True)
class EconomicHypothesis:
    hypothesis_id: str
    category: EconomicHypothesisCategory
    mechanism_statement: str
    predicted_direction: PredictedDirection
    horizon_bars: int
    failure_regime: str
    falsifying_test: str

    def __post_init__(self) -> None:
        _name(self.hypothesis_id, "hypothesis_id")
        for value, field in ((self.mechanism_statement, "mechanism_statement"),
                             (self.failure_regime, "failure_regime"),
                             (self.falsifying_test, "falsifying_test")):
            _name(value, field)
        if not isinstance(self.category, EconomicHypothesisCategory):
            raise StrategyGrammarError("hypothesis category must be an allow-listed economic class")
        if not isinstance(self.predicted_direction, PredictedDirection):
            raise StrategyGrammarError("predicted direction must be explicit and typed")
        _positive_bars(self.horizon_bars, "hypothesis horizon")


@dataclass(frozen=True, slots=True)
class StrategyGrammar:
    strategy_id: str
    version: str
    instrument_scope: InstrumentScope
    event_trigger: EventTrigger
    lookback_bars: int
    feature_transforms: tuple[FeatureTransform, ...]
    forecast_horizon_bars: int
    economic_hypotheses: tuple[EconomicHypothesis, ...]
    candidate_hypothesis_id: str
    entry: EntryRule
    exit: ExitRule
    allowed_order_actions: tuple[OrderAction, ...]

    def __post_init__(self) -> None:
        _name(self.strategy_id, "strategy_id")
        _name(self.version, "version")
        if not isinstance(self.instrument_scope, InstrumentScope):
            raise StrategyGrammarError("typed instrument scope is required")
        if not isinstance(self.event_trigger, EventTrigger):
            raise StrategyGrammarError("typed event trigger is required")
        _positive_bars(self.lookback_bars, "strategy lookback")
        _positive_bars(self.forecast_horizon_bars, "forecast horizon")
        _name(self.candidate_hypothesis_id, "candidate_hypothesis_id")
        if (not isinstance(self.economic_hypotheses, tuple) or not self.economic_hypotheses
                or any(not isinstance(row, EconomicHypothesis) for row in self.economic_hypotheses)):
            raise StrategyGrammarError("candidate must declare at least one typed economic hypothesis")
        hypotheses = {row.hypothesis_id: row for row in self.economic_hypotheses}
        if len(hypotheses) != len(self.economic_hypotheses):
            raise StrategyGrammarError("economic hypothesis IDs must be unique")
        if self.candidate_hypothesis_id not in hypotheses:
            raise StrategyGrammarError("candidate hypothesis ID is not declared")
        if hypotheses[self.candidate_hypothesis_id].horizon_bars != self.forecast_horizon_bars:
            raise StrategyGrammarError("candidate horizon must match its primary economic hypothesis")
        if not isinstance(self.feature_transforms, tuple) or any(
            not isinstance(row, FeatureTransform) for row in self.feature_transforms
        ):
            raise StrategyGrammarError("feature transforms must be a tuple of typed primitives")
        output_ids = [row.output_id for row in self.feature_transforms]
        if len(output_ids) != len(set(output_ids)):
            raise StrategyGrammarError("feature transform output IDs must be unique")
        if any(row.hypothesis_id not in hypotheses for row in self.feature_transforms):
            raise StrategyGrammarError("every feature must reference a declared economic hypothesis")
        trigger_features = {self.event_trigger.feature_id, self.entry.trigger.feature_id,
                            self.exit.trigger.feature_id}
        if not trigger_features.issubset(set(output_ids)):
            raise StrategyGrammarError("candidate triggers must reference declared feature transforms")
        if not isinstance(self.entry, EntryRule) or not isinstance(self.exit, ExitRule):
            raise StrategyGrammarError("typed entry and exit rules are required")
        if (not isinstance(self.allowed_order_actions, tuple) or not self.allowed_order_actions
                or any(not isinstance(action, OrderAction) for action in self.allowed_order_actions)
                or len(set(self.allowed_order_actions)) != len(self.allowed_order_actions)):
            raise StrategyGrammarError("allowed order actions must be typed, non-empty and unique")
        if self.entry.order_action not in self.allowed_order_actions:
            raise StrategyGrammarError("entry action is outside the strategy action mask")
        if self.exit.order_action not in self.allowed_order_actions:
            raise StrategyGrammarError("exit action is outside the strategy action mask")
        lookbacks = [self.event_trigger.lookback_bars, self.entry.trigger.lookback_bars,
                     self.exit.trigger.lookback_bars]
        lookbacks.extend(row.lookback_bars for row in self.feature_transforms)
        if max(lookbacks) > self.lookback_bars:
            raise StrategyGrammarError("trigger/feature lookback exceeds the strategy lookback bound")

    def body(self) -> dict[str, object]:
        return {"schema": "fb.strategy_grammar.v1", **asdict(self)}

    def canonical_json(self) -> str:
        return json.dumps(self.body(), sort_keys=True, separators=(",", ":"), allow_nan=False)

    def sha256(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


__all__ = [
    "Comparison", "EconomicHypothesis", "EconomicHypothesisCategory", "EntryRule",
    "EventTrigger", "ExitRule", "FeatureTransform", "InstrumentClass", "InstrumentScope",
    "OrderAction", "PredictedDirection", "StrategyGrammar", "StrategyGrammarError",
    "TransformKind",
]
