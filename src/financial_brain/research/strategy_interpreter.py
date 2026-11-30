"""Bounded, deterministic interpreter for the typed strategy candidate grammar.

This module evaluates local numeric histories only. It does not compile or execute
Python, access the network, mutate inputs, or create broker orders.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Mapping

from financial_brain.research.strategy_grammar import (
    Comparison,
    EventTrigger,
    OrderAction,
    StrategyGrammar,
    StrategyGrammarError,
    TransformKind,
)
from financial_brain.research.strategy_constraints import (
    StrategyAccessPlan,
    validate_access_plan,
    validate_required_context_declarations,
)
from financial_brain.research.strategy_budget import enforce_structural_limits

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


@dataclass(frozen=True, slots=True)
class CrossSectionObservation:
    instrument_id: str
    group_id: str
    value: float
    available_at: datetime

    def __post_init__(self) -> None:
        if not self.instrument_id or not self.group_id:
            raise StrategyGrammarError("cross-sectional observations need instrument and group IDs")
        if isinstance(self.value, bool) or not isinstance(self.value, (int, float)) or not math.isfinite(self.value):
            raise StrategyGrammarError("cross-sectional values must be finite numbers")
        if not isinstance(self.available_at, datetime) or self.available_at.tzinfo is None:
            raise StrategyGrammarError("cross-sectional availability timestamps must be timezone-aware")


@dataclass(frozen=True, slots=True)
class EvaluationContext:
    instrument_id: str
    bar_interval: timedelta
    benchmarks: Mapping[str, tuple[FeaturePoint, ...]]
    cross_sections: Mapping[str, tuple[tuple[CrossSectionObservation, ...], ...]]
    event_times: Mapping[str, tuple[datetime | None, ...]]
    access_plan: StrategyAccessPlan = field(default_factory=StrategyAccessPlan)

    def __post_init__(self) -> None:
        if not self.instrument_id:
            raise StrategyGrammarError("evaluation context requires an instrument ID")
        if not isinstance(self.bar_interval, timedelta) or self.bar_interval.total_seconds() <= 0:
            raise StrategyGrammarError("bar interval must be a positive duration")
        if any(not isinstance(value, Mapping) for value in (self.benchmarks, self.cross_sections, self.event_times)):
            raise StrategyGrammarError("evaluation context data must be mappings")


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
    if kind in (TransformKind.ROLLING_RANK, TransformKind.DECILE):
        if len(values) < lookback:
            raise StrategyGrammarError(f"{kind.value} requires a full lookback window")
        out = []
        for end in range(lookback, len(values) + 1):
            window = values[end - lookback:end]
            value = window[-1]
            rank = (sum(x < value for x in window) + 0.5 * sum(x == value for x in window)) / len(window)
            out.append(float(max(1, min(10, math.ceil(rank * 10)))) if kind is TransformKind.DECILE else rank)
        return tuple(out)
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


def _context_transform(
    kind: TransformKind,
    transform_id: str,
    source: tuple[float, ...],
    points: tuple[FeaturePoint, ...],
    context: EvaluationContext,
    lookback: int,
) -> tuple[float, ...]:
    if kind is TransformKind.RELATIVE_STRENGTH:
        benchmark = context.benchmarks.get(transform_id)
        if benchmark is None or len(benchmark) != len(points):
            raise StrategyGrammarError("relative strength requires a timestamp-aligned benchmark history")
        if any(not isinstance(sample, FeaturePoint) for sample in benchmark):
            raise StrategyGrammarError("benchmark history must contain FeaturePoint values")
        if any(sample.available_at != point.available_at for sample, point in zip(benchmark, points, strict=True)):
            raise StrategyGrammarError("relative-strength benchmark timestamps must match the source")
        if len(source) <= lookback:
            raise StrategyGrammarError("relative strength requires more history than its lookback")
        result = []
        for i in range(lookback, len(source)):
            base = i - lookback
            if source[base] == 0 or benchmark[base].value == 0:
                raise StrategyGrammarError("relative strength is undefined for a zero base")
            asset_return = source[i] / source[base] - 1
            benchmark_return = benchmark[i].value / benchmark[base].value - 1
            result.append(_finite(asset_return - benchmark_return, "relative strength"))
        return tuple(result)
    if kind is TransformKind.EVENT_AGE:
        events = context.event_times.get(transform_id)
        if events is None or len(events) != len(points):
            raise StrategyGrammarError("event age requires one as-of event timestamp per source point")
        interval = context.bar_interval.total_seconds()
        result = []
        for event, point in zip(events, points, strict=True):
            if event is None:
                raise StrategyGrammarError("event age requires a known event clock for every point")
            if not isinstance(event, datetime) or event.tzinfo is None or event > point.available_at:
                raise StrategyGrammarError("event timestamp must be timezone-aware and available by its source point")
            result.append(_finite((point.available_at - event).total_seconds() / interval, "event age"))
        return tuple(result)
    frames = context.cross_sections.get(transform_id)
    if frames is None or len(frames) != len(points):
        raise StrategyGrammarError(f"{kind.value} requires one cross-sectional frame per source point")
    result = []
    work = 0
    for point, raw_value, frame in zip(points, source, frames, strict=True):
        if not frame or len(frame) > MAX_HISTORY:
            raise StrategyGrammarError("cross-sectional frame is empty or exceeds its size bound")
        work += len(frame)
        if work > MAX_EVALUATION_CELLS:
            raise StrategyGrammarError("cross-sectional transform exceeds interpreter work bound")
        if any(not isinstance(row, CrossSectionObservation) for row in frame):
            raise StrategyGrammarError("cross-sectional frames must contain typed observations")
        if any(row.available_at > point.available_at for row in frame):
            raise StrategyGrammarError("future-available cross-sectional row is not valid")
        if len({row.instrument_id for row in frame}) != len(frame):
            raise StrategyGrammarError("cross-sectional instrument IDs must be unique within each frame")
        matching = [row for row in frame if row.instrument_id == context.instrument_id]
        if len(matching) != 1:
            raise StrategyGrammarError("each cross-sectional frame must contain the instrument exactly once")
        current = matching[0]
        if current.value != raw_value:
            raise StrategyGrammarError("cross-sectional instrument value must match its source feature")
        group = [row.value for row in frame if row.group_id == current.group_id]
        if not group:
            raise StrategyGrammarError("cross-sectional group has no observations")
        if kind is TransformKind.SECTOR_NEUTRALIZE:
            result.append(_finite(current.value - math.fsum(group) / len(group), "sector neutralization"))
        else:
            rank = (sum(x < current.value for x in group) + 0.5 * sum(x == current.value for x in group)) / len(group)
            result.append(rank)
    return tuple(result)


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
    context: EvaluationContext | None = None,
    access_plan: StrategyAccessPlan | None = None,
) -> Evaluation:
    """Evaluate a grammar against as-of local histories and emit a paper intent proposal."""
    if not isinstance(grammar, StrategyGrammar):
        raise StrategyGrammarError("interpreter accepts only a typed StrategyGrammar")
    enforce_structural_limits(grammar)
    if not isinstance(decision_at, datetime) or decision_at.tzinfo is None:
        raise StrategyGrammarError("decision_at must be timezone-aware")
    if len(grammar.feature_transforms) > MAX_TRANSFORMS:
        raise StrategyGrammarError("transform count exceeds interpreter bound")
    if grammar.lookback_bars > MAX_LOOKBACK:
        raise StrategyGrammarError("strategy lookback exceeds interpreter bound")
    if len(inputs) > MAX_TRANSFORMS * 4:
        raise StrategyGrammarError("input feature count exceeds interpreter bound")
    if access_plan is not None and context is not None and access_plan != context.access_plan:
        raise StrategyGrammarError("evaluation and context access plans must agree")
    effective_plan = access_plan if access_plan is not None else (
        context.access_plan if context is not None else StrategyAccessPlan()
    )
    validate_access_plan(effective_plan, decision_at)
    transform_kinds = tuple((row.output_id, row.kind.value) for row in grammar.feature_transforms)
    validate_required_context_declarations(transform_kinds, effective_plan)
    if context is not None:
        context_maps = (context.benchmarks, context.cross_sections, context.event_times)
        if sum(len(values) for values in context_maps) > MAX_TRANSFORMS * 4:
            raise StrategyGrammarError("evaluation context map exceeds interpreter bound")
        context_cells = 0
        for history in context.benchmarks.values():
            if not isinstance(history, tuple) or len(history) > MAX_HISTORY:
                raise StrategyGrammarError("benchmark history exceeds interpreter bound")
            context_cells += len(history)
        for frames in context.cross_sections.values():
            if not isinstance(frames, tuple) or len(frames) > MAX_HISTORY:
                raise StrategyGrammarError("cross-sectional history exceeds interpreter bound")
            if any(not isinstance(frame, tuple) for frame in frames):
                raise StrategyGrammarError("cross-sectional frames must be immutable tuples")
            context_cells += sum(len(frame) for frame in frames)
        for events in context.event_times.values():
            if not isinstance(events, tuple) or len(events) > MAX_HISTORY:
                raise StrategyGrammarError("event clock history exceeds interpreter bound")
            context_cells += len(events)
        if context_cells > MAX_EVALUATION_CELLS:
            raise StrategyGrammarError("evaluation context exceeds interpreter work bound")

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
        if any(left.available_at >= right.available_at for left, right in zip(points, points[1:])):
            raise StrategyGrammarError("feature availability timestamps must be strictly increasing")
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
                TransformKind.ROLLING_RANK, TransformKind.DECILE, TransformKind.ZSCORE,
                TransformKind.REALIZED_VOLATILITY,
            ) else 1)
            if estimated_work > MAX_EVALUATION_CELLS:
                raise StrategyGrammarError("transform evaluation exceeds interpreter work bound")
            if transform.kind in (TransformKind.RELATIVE_STRENGTH, TransformKind.EVENT_AGE,
                                  TransformKind.SECTOR_NEUTRALIZE, TransformKind.CROSS_SECTIONAL_GROUP):
                raw_points = histories.get(transform.source_feature)
                if context is None or raw_points is None or len(raw_points) != len(source):
                    raise StrategyGrammarError(f"{transform.kind.value} requires an aligned typed evaluation context")
                result = _context_transform(transform.kind, transform.output_id, source, raw_points, context,
                                            transform.lookback_bars)
                if transform.kind is TransformKind.RELATIVE_STRENGTH:
                    join = next(row for row in effective_plan.joins
                                if row.join_id == f"benchmark:{transform.output_id}")
                    benchmark = context.benchmarks[transform.output_id]
                    if (join.left_as_of, join.right_available_at) != (
                        raw_points[-1].available_at, benchmark[-1].available_at,
                    ):
                        raise StrategyGrammarError("benchmark join declaration does not attest the supplied histories")
                elif transform.kind in (TransformKind.SECTOR_NEUTRALIZE, TransformKind.CROSS_SECTIONAL_GROUP):
                    join = next(row for row in effective_plan.joins
                                if row.join_id == f"cross_section:{transform.output_id}")
                    frames = context.cross_sections[transform.output_id]
                    if any(point.available_at - row.available_at > join.max_staleness
                           for point, frame in zip(raw_points, frames, strict=True) for row in frame):
                        raise StrategyGrammarError("cross-sectional as-of join exceeds staleness bound")
                    latest_right = max(row.available_at for row in frames[-1])
                    if (join.left_as_of, join.right_available_at) != (raw_points[-1].available_at, latest_right):
                        raise StrategyGrammarError("cross-sectional join declaration does not attest the supplied frames")
                    pivot = next(row for row in effective_plan.pivots
                                 if row.pivot_id == f"cross_section:{transform.output_id}")
                    actual_availability = tuple(row.available_at for frame in frames for row in frame)
                    if pivot.source_available_at != actual_availability:
                        raise StrategyGrammarError("pivot availability declaration does not match supplied rows")
                elif transform.kind is TransformKind.EVENT_AGE:
                    events = context.event_times[transform.output_id]
                    refs = tuple(row for row in effective_plan.temporal_references
                                 if row.reference_id == f"event:{transform.output_id}")
                    if len(refs) != len(events) or any(
                        ref.observed_at != event or ref.available_at > point.available_at
                        for ref, event, point in zip(refs, events, raw_points, strict=True)
                    ):
                        raise StrategyGrammarError("event temporal references do not attest each as-of event clock")
            else:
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


__all__ = ["CrossSectionObservation", "Evaluation", "EvaluationContext", "FeaturePoint", "evaluate_strategy"]
