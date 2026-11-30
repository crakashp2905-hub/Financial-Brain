"""Static conservative cost and minimum-horizon screen for strategy concepts."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from enum import StrEnum


def _sha(value: str) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _finite(value: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


class CostGateStatus(StrEnum):
    PASS_ASSUMPTIONS_ONLY = "PASS_ASSUMPTIONS_ONLY"
    REJECT_COST_DOMINATED = "REJECT_COST_DOMINATED"
    REJECT_CAPACITY = "REJECT_CAPACITY"
    REJECT_TURNOVER = "REJECT_TURNOVER"
    REJECT_MULTIPLE = "REJECT_MULTIPLE"
    INCOMPLETE_INPUTS = "INCOMPLETE_INPUTS"


@dataclass(frozen=True, slots=True)
class CostSchedule:
    schedule_id: str
    market: str
    instrument_class: str
    effective_from: date
    effective_through: date | None
    variable_cost_bps_per_side: tuple[tuple[str, float], ...]
    maximum_fixed_fee_per_order_inr: float
    source_sha256: str

    def __post_init__(self) -> None:
        if not all(isinstance(value, str) and value.strip() for value in (
            self.schedule_id, self.market, self.instrument_class,
        )):
            raise ValueError("cost schedule needs market, instrument class and schedule IDs")
        if not isinstance(self.effective_from, date) or (
            self.effective_through is not None and not isinstance(self.effective_through, date)
        ):
            raise ValueError("cost schedule effectiveness must use dates")
        if self.effective_through is not None and self.effective_through < self.effective_from:
            raise ValueError("cost schedule end date precedes its start")
        if not isinstance(self.variable_cost_bps_per_side, tuple) or not self.variable_cost_bps_per_side:
            raise ValueError("cost schedule requires explicit per-side variable cost components")
        if any(not isinstance(row, tuple) or len(row) != 2 or not isinstance(row[0], str)
               or not row[0].strip() or not _finite(row[1]) or row[1] < 0
               for row in self.variable_cost_bps_per_side):
            raise ValueError("cost components must be named, finite and non-negative bps")
        if len({name for name, _ in self.variable_cost_bps_per_side}) != len(self.variable_cost_bps_per_side):
            raise ValueError("cost component names must be unique")
        required_components = {
            "brokerage", "exchange_transaction", "regulatory", "taxes", "spread", "slippage", "market_impact",
        }
        if not required_components.issubset({name for name, _ in self.variable_cost_bps_per_side}):
            raise ValueError("upper-bound schedule must explicitly cover brokerage, exchange, regulatory, tax, spread, slippage and impact")
        if not _finite(self.maximum_fixed_fee_per_order_inr) or self.maximum_fixed_fee_per_order_inr < 0:
            raise ValueError("fixed fee bound must be finite and non-negative")
        if not _sha(self.source_sha256):
            raise ValueError("cost schedule must bind to a source SHA-256")


@dataclass(frozen=True, slots=True)
class CostConcept:
    market: str
    instrument_class: str
    decision_date: date
    round_trip_notional_inr: float
    average_daily_value_inr: float
    max_daily_participation: float
    forecast_horizon_bars: int
    bar_minutes: int
    session_minutes: int
    round_trips_per_session: int
    optimistic_gross_edge_upper_bps_per_bar: float
    gross_edge_basis: str
    gross_edge_source_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.market, str) or not self.market.strip() or not isinstance(self.instrument_class, str) or not self.instrument_class.strip():
            raise ValueError("cost concept needs market and instrument-class scope")
        if not isinstance(self.decision_date, date):
            raise ValueError("decision date must be a date")
        for value, name in ((self.round_trip_notional_inr, "round-trip notional"),
                             (self.average_daily_value_inr, "average daily value")):
            if not _finite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if not _finite(self.max_daily_participation) or not 0 < self.max_daily_participation <= 1:
            raise ValueError("maximum daily participation must be in (0, 1]")
        for value, name in ((self.forecast_horizon_bars, "forecast horizon"),
                             (self.bar_minutes, "bar minutes"), (self.session_minutes, "session minutes"),
                             (self.round_trips_per_session, "round trips per session")):
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if not _finite(self.optimistic_gross_edge_upper_bps_per_bar) or self.optimistic_gross_edge_upper_bps_per_bar < 0:
            raise ValueError("optimistic gross edge bound must be finite and non-negative")
        if not isinstance(self.gross_edge_basis, str) or not self.gross_edge_basis.strip():
            raise ValueError("gross edge bound requires a basis description")
        if not _sha(self.gross_edge_source_sha256):
            raise ValueError("gross edge bound must bind to a source SHA-256")


@dataclass(frozen=True, slots=True)
class CostPreflightResult:
    status: CostGateStatus
    reasons: tuple[str, ...]
    variable_round_trip_bps: float
    fixed_round_trip_bps: float
    total_cost_upper_bound_bps: float
    optimistic_gross_edge_upper_bound_bps: float
    minimum_tradable_horizon_bars: int | None
    maximum_round_trips_per_session: int | None
    estimated_cost_upper_bound_per_session_inr: float
    estimated_participation_per_side: float
    net_upper_bound_bps_under_assumptions: float
    schedule_source_sha256: str
    gross_edge_source_sha256: str


def estimate_cost_preflight(schedule: CostSchedule, concept: CostConcept) -> CostPreflightResult:
    """Estimate a two-sided cost envelope and reject cost/capacity/turnover-infeasible concepts."""
    if not isinstance(schedule, CostSchedule) or not isinstance(concept, CostConcept):
        raise ValueError("cost preflight requires typed schedule and concept inputs")
    if (schedule.market, schedule.instrument_class) != (concept.market, concept.instrument_class):
        return CostPreflightResult(
            CostGateStatus.INCOMPLETE_INPUTS, ("COST_SCHEDULE_SCOPE_MISMATCH",), 0.0, 0.0, 0.0,
            concept.optimistic_gross_edge_upper_bps_per_bar * concept.forecast_horizon_bars,
            None, None, 0.0, concept.round_trip_notional_inr / concept.average_daily_value_inr,
            0.0, schedule.source_sha256, concept.gross_edge_source_sha256,
        )
    if concept.decision_date < schedule.effective_from or (
        schedule.effective_through is not None and concept.decision_date > schedule.effective_through
    ):
        return CostPreflightResult(
            CostGateStatus.INCOMPLETE_INPUTS, ("COST_SCHEDULE_NOT_EFFECTIVE",), 0.0, 0.0, 0.0,
            concept.optimistic_gross_edge_upper_bps_per_bar * concept.forecast_horizon_bars,
            None, None, 0.0, concept.round_trip_notional_inr / concept.average_daily_value_inr,
            0.0, schedule.source_sha256, concept.gross_edge_source_sha256,
        )

    one_way_variable = math.fsum(value for _, value in schedule.variable_cost_bps_per_side)
    variable_round_trip = 2 * one_way_variable
    fixed_round_trip = (2 * schedule.maximum_fixed_fee_per_order_inr
                        / concept.round_trip_notional_inr * 10_000)
    cost_upper = variable_round_trip + fixed_round_trip
    gross_upper = concept.optimistic_gross_edge_upper_bps_per_bar * concept.forecast_horizon_bars
    edge_per_bar = concept.optimistic_gross_edge_upper_bps_per_bar
    minimum_horizon = None if edge_per_bar == 0 else max(1, math.ceil(cost_upper / edge_per_bar))
    session_bars = concept.session_minutes / concept.bar_minutes
    max_round_trips = None if minimum_horizon is None else math.floor(session_bars / minimum_horizon)
    participation = (concept.round_trip_notional_inr * concept.round_trips_per_session
                     / concept.average_daily_value_inr)
    daily_cost_inr = cost_upper / 10_000 * concept.round_trip_notional_inr * concept.round_trips_per_session
    reasons: list[str] = []
    if minimum_horizon is None or minimum_horizon > concept.forecast_horizon_bars:
        reasons.append("ROUND_TRIP_COST_EXCEEDS_OPTIMISTIC_HORIZON_EDGE")
    if participation > concept.max_daily_participation:
        reasons.append("TURNOVER_EXCEEDS_DAILY_PARTICIPATION_CAP")
    if max_round_trips is not None and concept.round_trips_per_session > max_round_trips:
        reasons.append("TURNOVER_RATE_EXCEEDS_MINIMUM_HORIZON_CAPACITY")
    if len(reasons) > 1:
        status = CostGateStatus.REJECT_MULTIPLE
    elif reasons:
        status = (CostGateStatus.REJECT_CAPACITY if reasons[0] == "TURNOVER_EXCEEDS_DAILY_PARTICIPATION_CAP"
                  else CostGateStatus.REJECT_TURNOVER if reasons[0] == "TURNOVER_RATE_EXCEEDS_MINIMUM_HORIZON_CAPACITY"
                  else CostGateStatus.REJECT_COST_DOMINATED)
    else:
        status = CostGateStatus.PASS_ASSUMPTIONS_ONLY
    return CostPreflightResult(
        status, tuple(reasons), variable_round_trip, fixed_round_trip, cost_upper, gross_upper,
        minimum_horizon, max_round_trips, daily_cost_inr, participation, gross_upper - cost_upper,
        schedule.source_sha256, concept.gross_edge_source_sha256,
    )


__all__ = [
    "CostConcept", "CostGateStatus", "CostPreflightResult", "CostSchedule", "estimate_cost_preflight",
]
