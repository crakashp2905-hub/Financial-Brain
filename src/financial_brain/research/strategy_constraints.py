"""Declarative point-in-time, join, pivot and calendar constraints for strategy programs."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from financial_brain.research.strategy_grammar import StrategyGrammarError

MAX_ACCESS_DECLARATIONS = 4_096


class JoinCardinality(StrEnum):
    ONE_TO_ONE = "ONE_TO_ONE"
    MANY_TO_ONE = "MANY_TO_ONE"


class JoinMode(StrEnum):
    EXACT = "EXACT"
    ASOF = "ASOF"


class PivotAggregation(StrEnum):
    SUM = "SUM"
    MEAN = "MEAN"
    MIN = "MIN"
    MAX = "MAX"


@dataclass(frozen=True, slots=True)
class TemporalReference:
    reference_id: str
    observed_at: datetime
    available_at: datetime


@dataclass(frozen=True, slots=True)
class JoinDeclaration:
    join_id: str
    left_key: str
    right_key: str
    cardinality: JoinCardinality
    mode: JoinMode
    left_as_of: datetime
    right_available_at: datetime
    max_staleness: timedelta


@dataclass(frozen=True, slots=True)
class PivotDeclaration:
    pivot_id: str
    row_key: str
    column_key: str
    value_key: str
    source_available_at: tuple[datetime, ...]
    unique_cells: bool
    aggregation: PivotAggregation | None = None


@dataclass(frozen=True, slots=True)
class CalendarOffset:
    offset_id: str
    anchor: datetime
    offset_days: int
    available_from: datetime
    available_through: datetime


@dataclass(frozen=True, slots=True)
class StrategyAccessPlan:
    temporal_references: tuple[TemporalReference, ...] = ()
    joins: tuple[JoinDeclaration, ...] = ()
    pivots: tuple[PivotDeclaration, ...] = ()
    calendar_offsets: tuple[CalendarOffset, ...] = ()


def _aware(value: datetime, label: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise StrategyGrammarError(f"{label} must be timezone-aware")


def validate_access_plan(plan: StrategyAccessPlan, decision_at: datetime) -> None:
    """Reject implicit/ambiguous joins, lookahead pivots, future refs and uncovered offsets."""
    if not isinstance(plan, StrategyAccessPlan):
        raise StrategyGrammarError("program access plan must be typed")
    _aware(decision_at, "decision_at")
    collections = (plan.temporal_references, plan.joins, plan.pivots, plan.calendar_offsets)
    if any(not isinstance(rows, tuple) for rows in collections):
        raise StrategyGrammarError("access plan declarations must be immutable tuples")
    if sum(len(rows) for rows in collections) > MAX_ACCESS_DECLARATIONS:
        raise StrategyGrammarError("access plan exceeds declaration bound")

    seen_refs: set[tuple[str, datetime, datetime]] = set()
    for ref in plan.temporal_references:
        if not isinstance(ref, TemporalReference) or not ref.reference_id.strip():
            raise StrategyGrammarError("temporal references need typed non-empty IDs")
        _aware(ref.observed_at, "observed_at")
        _aware(ref.available_at, "available_at")
        key = (ref.reference_id, ref.observed_at, ref.available_at)
        if key in seen_refs:
            raise StrategyGrammarError("duplicate temporal reference")
        seen_refs.add(key)
        if ref.available_at < ref.observed_at:
            raise StrategyGrammarError("reference cannot be available before observation")
        if ref.observed_at > decision_at or ref.available_at > decision_at:
            raise StrategyGrammarError("future temporal reference is prohibited")

    join_ids: set[str] = set()
    for join in plan.joins:
        if not isinstance(join, JoinDeclaration):
            raise StrategyGrammarError("joins must use typed declarations")
        if not all(isinstance(value, str) and value.strip() for value in
                   (join.join_id, join.left_key, join.right_key)):
            raise StrategyGrammarError("joins require explicit IDs and both join keys; implicit joins are prohibited")
        if join.join_id in join_ids:
            raise StrategyGrammarError("join IDs must be unique")
        join_ids.add(join.join_id)
        if not isinstance(join.cardinality, JoinCardinality) or not isinstance(join.mode, JoinMode):
            raise StrategyGrammarError("join cardinality and temporal mode must be allow-listed")
        _aware(join.left_as_of, "join left_as_of")
        _aware(join.right_available_at, "join right_available_at")
        if not isinstance(join.max_staleness, timedelta) or join.max_staleness < timedelta(0):
            raise StrategyGrammarError("join max_staleness must be a non-negative duration")
        if join.left_as_of > decision_at or join.right_available_at > decision_at:
            raise StrategyGrammarError("join references data beyond decision time")
        if join.right_available_at > join.left_as_of:
            raise StrategyGrammarError("as-of join would select a future right-side row")
        if join.left_as_of - join.right_available_at > join.max_staleness:
            raise StrategyGrammarError("as-of join exceeds declared staleness bound")
        if join.mode is JoinMode.EXACT and join.left_as_of != join.right_available_at:
            raise StrategyGrammarError("exact join timestamps must match")

    pivot_ids: set[str] = set()
    for pivot in plan.pivots:
        if not isinstance(pivot, PivotDeclaration):
            raise StrategyGrammarError("pivots must use typed declarations")
        if not all(isinstance(value, str) and value.strip() for value in
                   (pivot.pivot_id, pivot.row_key, pivot.column_key, pivot.value_key)):
            raise StrategyGrammarError("pivot row, column and value keys must be declared explicitly")
        if pivot.pivot_id in pivot_ids:
            raise StrategyGrammarError("pivot IDs must be unique")
        pivot_ids.add(pivot.pivot_id)
        if not isinstance(pivot.source_available_at, tuple):
            raise StrategyGrammarError("pivot source availability must be an immutable tuple")
        if not pivot.unique_cells and not isinstance(pivot.aggregation, PivotAggregation):
            raise StrategyGrammarError("duplicate pivot cells require an explicit aggregation")
        for available_at in pivot.source_available_at:
            _aware(available_at, "pivot source availability")
            if available_at > decision_at:
                raise StrategyGrammarError("lookahead pivot source is unavailable at decision time")

    offset_ids: set[str] = set()
    for offset in plan.calendar_offsets:
        if not isinstance(offset, CalendarOffset) or not offset.offset_id.strip():
            raise StrategyGrammarError("calendar offsets need typed non-empty IDs")
        if offset.offset_id in offset_ids:
            raise StrategyGrammarError("calendar offset IDs must be unique")
        offset_ids.add(offset.offset_id)
        if type(offset.offset_days) is not int or abs(offset.offset_days) > 3_650:
            raise StrategyGrammarError("calendar offset must be an integer within ten years")
        for value, label in ((offset.anchor, "offset anchor"),
                             (offset.available_from, "coverage start"),
                             (offset.available_through, "coverage end")):
            _aware(value, label)
        if offset.anchor > decision_at:
            raise StrategyGrammarError("calendar offset anchor is beyond decision time")
        if offset.available_from > offset.available_through:
            raise StrategyGrammarError("calendar coverage start must not follow its end")
        target = offset.anchor + timedelta(days=offset.offset_days)
        if target > decision_at:
            raise StrategyGrammarError("calendar offset references beyond decision time")
        if target < offset.available_from or target > offset.available_through:
            raise StrategyGrammarError("calendar offset is outside available data coverage")


def validate_required_context_declarations(
    transform_kinds: tuple[tuple[str, str], ...], plan: StrategyAccessPlan,
) -> None:
    """Require explicit, typed joins/pivots for context-dependent strategy primitives."""
    joins = {row.join_id: row for row in plan.joins}
    pivots = {row.pivot_id: row for row in plan.pivots}
    for output_id, kind in transform_kinds:
        if kind == "RELATIVE_STRENGTH":
            declaration = joins.get(f"benchmark:{output_id}")
            if declaration is None or declaration.cardinality is not JoinCardinality.ONE_TO_ONE or declaration.mode is not JoinMode.EXACT or (
                declaration.left_key, declaration.right_key
            ) != ("source.available_at", "benchmark.available_at"):
                raise StrategyGrammarError("relative strength requires an explicit exact-time benchmark join")
        elif kind in ("SECTOR_NEUTRALIZE", "CROSS_SECTIONAL_GROUP"):
            join = joins.get(f"cross_section:{output_id}")
            pivot = pivots.get(f"cross_section:{output_id}")
            if join is None or join.cardinality is not JoinCardinality.ONE_TO_ONE or join.mode is not JoinMode.ASOF or (
                join.left_key, join.right_key
            ) != ("source.instrument_id", "cross_section.instrument_id"):
                raise StrategyGrammarError("cross-sectional feature requires an explicit as-of instrument join")
            if pivot is None or not pivot.unique_cells or (pivot.row_key, pivot.column_key, pivot.value_key) != (
                "instrument_id", "group_id", "value",
            ):
                raise StrategyGrammarError("cross-sectional feature requires declared instrument/group/value pivot keys")
        elif kind == "EVENT_AGE" and not any(
            row.reference_id == f"event:{output_id}" for row in plan.temporal_references
        ):
            raise StrategyGrammarError("event-age feature requires a declared event temporal reference")


__all__ = [
    "CalendarOffset", "JoinCardinality", "JoinDeclaration", "JoinMode", "PivotAggregation",
    "PivotDeclaration", "StrategyAccessPlan", "TemporalReference", "validate_access_plan",
    "validate_required_context_declarations",
]
