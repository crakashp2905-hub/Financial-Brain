"""Bounded, deterministic interpreter for the typed strategy candidate grammar.

This module evaluates local numeric histories only. It does not compile or execute
Python, access the network, mutate inputs, or create broker orders.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Mapping

from financial_brain.research.strategy_grammar import (
    Comparison,
    EventTrigger,
    OrderAction,
    StrategyGrammar,
    StrategyGrammarError,
    TransformKind,
)

MAX_HISTORY = 10_000
MAX_TRANSFORMS = 64
MAX_LOOKBACK = 2_048
MAX_EVALUATION_CELLS = 65_536


@dataclass(frozen=True, slots=True)
class FeaturePoint:
    value: float
    available_at: datetime

    def __post_init__(self) -> None:
        if isinstance(self.value, bool) or not isinstance(self.value, (int, float)) or not math.isfinite(self.value):
            raise StrategyGrammarError("feature values must be finite numbers")
        if not isinstance(self.available_at, datetime) or self.available_at.tzinfo is None:
            raise StrategyGrammarError("feature availability timestamps must be timezone-aware")


@dataclass(frozen=True, slots=True)
class Evaluation:
    grammar_sha256: str
    decision_at: datetime
    feature_values: tuple[tuple[str, float], ...]
    entry_triggered: bool
    exit_triggered: bool
    proposed_action: OrderAction
    sha256: str


def _finite(value: float, label: str) -> float:
    if not math.isfinite(value):
        raise StrategyGrammarError(f"{label} produced a non-finite value")
    return value


def _series_transform(kind: TransformKind, values: tuple[float, ...], lookback: int) -> tuple[float, ...]:
    if not values:
        raise StrategyGrammarError("feature history is empty")
    if kind is TransformKind.IDENTITY:
        return values
    if kind is TransformKind.LAG:
        if len(values) <= lookback:
            raise StrategyGrammarError("lag requires more history than is available")
        return values[:-lookback]
    if kind is TransformKind.PERCENT_CHANGE:
        if len(values) <= lookback:
            raise StrategyGrammarError("percent change requires more history than is available")
        out = []
        for i in range(lookback, len(values)):
            base = values[i - lookback]
            if base == 0:
                raise StrategyGrammarError("percent change is undefined for a zero base")
            out.append(_finite(values[i] / base - 1.0, "percent change"))
        return tuple(out)
    if kind in (TransformKind.ZSCORE, TransformKind.REALIZED_VOLATILITY):
        if len(values) < lookback:
            raise StrategyGrammarError(f"{kind.value} requires a full lookback window")
        out = []
        for end in range(lookback, len(values) + 1):
            window = values[end - lookback:end]
            mean = math.fsum(window) / lookback
            variance = math.fsum((x - mean) ** 2 for x in window) / lookback
            if kind is TransformKind.ZSCORE:
                sd = math.sqrt(variance)
                out.append(0.0 if sd == 0 else _finite((window[-1] - mean) / sd, "z-score"))
            else:
                # Population standard deviation of log returns; input is interpreted as prices.
                if len(window) < 2 or any(x <= 0 for x in window):
                    raise StrategyGrammarError("realized volatility requires positive prices and a 2+ bar window")
                returns = tuple(math.log(window[i] / window[i - 1]) for i in range(1, len(window)))
                rmean = math.fsum(returns) / len(returns)
                out.append(_finite(math.sqrt(math.fsum((x - rmean) ** 2 for x in returns) / len(returns)), "volatility"))
        return tuple(out)
    raise StrategyGrammarError(f"transform {kind.value} requires cross-sectional/event context not supported by this interpreter")


def _triggered(trigger: EventTrigger, values: tuple[float, ...]) -> bool:
    if not values:
        return False
    current = values[-1]
    threshold = float(trigger.threshold)
    if trigger.comparison is Comparison.GT:
        return current > threshold
    if trigger.comparison is Comparison.GTE:
        return current >= threshold
    if trigger.comparison is Comparison.LT:
        return current < threshold
    if trigger.comparison is Comparison.LTE:
        return current <= threshold
    if len(values) < 2:
        return False
    previous = values[-2]
    if trigger.comparison is Comparison.CROSS_ABOVE:
        return previous <= threshold < current
    return previous >= threshold > current


def evaluate_strategy(
    grammar: StrategyGrammar,
    inputs: Mapping[str, tuple[FeaturePoint, ...]],
    decision_at: datetime,
) -> Evaluation:
    """Evaluate a grammar against as-of local histories and emit a paper intent proposal."""
    if not isinstance(grammar, StrategyGrammar):
        raise StrategyGrammarError("interpreter accepts only a typed StrategyGrammar")
    if not isinstance(decision_at, datetime) or decision_at.tzinfo is None:
        raise StrategyGrammarError("decision_at must be timezone-aware")
    if len(grammar.feature_transforms) > MAX_TRANSFORMS:
        raise StrategyGrammarError("transform count exceeds interpreter bound")
    if grammar.lookback_bars > MAX_LOOKBACK:
        raise StrategyGrammarError("strategy lookback exceeds interpreter bound")
    if len(inputs) > MAX_TRANSFORMS * 4:
        raise StrategyGrammarError("input feature count exceeds interpreter bound")

    histories: dict[str, tuple[FeaturePoint, ...]] = {}
    total_points = 0
    for name, points in inputs.items():
        if not isinstance(name, str) or not name or not isinstance(points, tuple):
            raise StrategyGrammarError("inputs must map feature IDs to immutable point tuples")
        if len(points) > MAX_HISTORY:
            raise StrategyGrammarError("feature history exceeds interpreter bound")
        total_points += len(points)
        if total_points > MAX_EVALUATION_CELLS:
            raise StrategyGrammarError("total input work exceeds interpreter bound")
        if any(not isinstance(point, FeaturePoint) for point in points):
            raise StrategyGrammarError("feature histories must contain FeaturePoint values")
        ordered = tuple(sorted(points, key=lambda point: point.available_at))
        if ordered != points:
            raise StrategyGrammarError("feature points must be ordered by availability timestamp")
        if any(point.available_at > decision_at for point in points):
            raise StrategyGrammarError("future-available feature data is not valid at decision time")
        histories[name] = points

    transformed: dict[str, tuple[float, ...]] = {}
    pending = list(grammar.feature_transforms)
    estimated_work = total_points
    while pending:
        progressed = False
        for transform in tuple(pending):
            source = transformed.get(transform.source_feature)
            if source is None:
                raw = histories.get(transform.source_feature)
                if raw is not None:
                    source = tuple(float(point.value) for point in raw)
            if source is None:
                continue
            if transform.lookback_bars > MAX_LOOKBACK:
                raise StrategyGrammarError("transform lookback exceeds interpreter bound")
            estimated_work += len(source) * (transform.lookback_bars if transform.kind in (
                TransformKind.ZSCORE, TransformKind.REALIZED_VOLATILITY,
            ) else 1)
            if estimated_work > MAX_EVALUATION_CELLS:
                raise StrategyGrammarError("transform evaluation exceeds interpreter work bound")
            result = _series_transform(transform.kind, source, transform.lookback_bars)
            transformed[transform.output_id] = result
            pending.remove(transform)
            progressed = True
        if not progressed:
            names = ", ".join(row.output_id for row in pending)
            raise StrategyGrammarError(f"transform dependencies are missing or cyclic: {names}")

    event = transformed[grammar.event_trigger.feature_id]
    entry = transformed[grammar.entry.trigger.feature_id]
    exit_values = transformed[grammar.exit.trigger.feature_id]
    event_triggered = _triggered(grammar.event_trigger, event)
    entry_triggered = event_triggered and _triggered(grammar.entry.trigger, entry)
    exit_triggered = _triggered(grammar.exit.trigger, exit_values)
    action = grammar.entry.order_action if entry_triggered else (
        grammar.exit.order_action if exit_triggered else OrderAction.NO_TRADE
    )
    if action not in grammar.allowed_order_actions:
        raise StrategyGrammarError("interpreter proposed an action outside the strategy action mask")

    latest = tuple(sorted((name, values[-1]) for name, values in transformed.items() if values))
    payload = {
        "grammar_sha256": grammar.sha256(),
        "decision_at": decision_at.isoformat(),
        "feature_values": latest,
        "entry_triggered": entry_triggered,
        "exit_triggered": exit_triggered,
        "proposed_action": action.value,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return Evaluation(grammar.sha256(), decision_at, latest, entry_triggered, exit_triggered, action, digest)


__all__ = ["Evaluation", "FeaturePoint", "evaluate_strategy"]
