from datetime import date

import pytest

from financial_brain.research.strategy_cost_preflight import (
    CostConcept,
    CostGateStatus,
    CostSchedule,
    estimate_cost_preflight,
)


COMPONENTS = (
    ("brokerage", 0.5),
    ("exchange_transaction", 0.1),
    ("regulatory", 0.1),
    ("taxes", 0.2),
    ("spread", 2.0),
    ("slippage", 1.0),
    ("market_impact", 1.0),
)


def _schedule(components=COMPONENTS, scope=("NSE", "EQUITY")):
    return CostSchedule("nse-eq-v1", scope[0], scope[1], date(2026, 1, 1), None,
                        tuple(components), 20.0, "a" * 64)


def _concept(**changes):
    values = {
        "market": "NSE",
        "instrument_class": "EQUITY",
        "decision_date": date(2026, 11, 30),
        "round_trip_notional_inr": 100_000.0,
        "average_daily_value_inr": 1_000_000.0,
        "max_daily_participation": 0.20,
        "forecast_horizon_bars": 5,
        "bar_minutes": 5,
        "session_minutes": 375,
        "round_trips_per_session": 1,
        "optimistic_gross_edge_upper_bps_per_bar": 4.0,
        "gross_edge_basis": "deliberately optimistic pre-registered cap",
        "gross_edge_source_sha256": "b" * 64,
    }
    values.update(changes)
    return CostConcept(**values)


def test_round_trip_cost_is_conservative_sum_plus_fixed_fees_and_horizon_bound():
    result = estimate_cost_preflight(_schedule(), _concept())

    assert result.variable_round_trip_bps == pytest.approx(9.8)
    assert result.fixed_round_trip_bps == pytest.approx(4.0)
    assert result.total_cost_upper_bound_bps == pytest.approx(13.8)
    assert result.optimistic_gross_edge_upper_bound_bps == 20.0
    assert result.minimum_tradable_horizon_bars == 4
    assert result.net_upper_bound_bps_under_assumptions == pytest.approx(6.2)
    assert result.status is CostGateStatus.PASS_ASSUMPTIONS_ONLY


def test_cost_dominated_concept_is_rejected_against_explicit_optimistic_edge_cap():
    high_costs = tuple((name, 15.0 if name == "spread" else value) for name, value in COMPONENTS)
    result = estimate_cost_preflight(_schedule(high_costs), _concept())

    assert result.status is CostGateStatus.REJECT_COST_DOMINATED
    assert result.minimum_tradable_horizon_bars > 5
    assert "ROUND_TRIP_COST_EXCEEDS_OPTIMISTIC_HORIZON_EDGE" in result.reasons


def test_capacity_and_turnover_limits_are_reported_separately():
    capacity = estimate_cost_preflight(_schedule(), _concept(round_trips_per_session=5))
    assert capacity.status is CostGateStatus.REJECT_CAPACITY
    assert capacity.estimated_participation_per_side == pytest.approx(0.5)

    turnover = estimate_cost_preflight(
        _schedule(),
        _concept(average_daily_value_inr=100_000_000.0, round_trips_per_session=100),
    )
    assert turnover.status is CostGateStatus.REJECT_TURNOVER
    assert turnover.maximum_round_trips_per_session < 100


def test_missing_or_scope_mismatched_assumptions_fail_closed():
    no_edge = estimate_cost_preflight(_schedule(), _concept(optimistic_gross_edge_upper_bps_per_bar=0.0))
    assert no_edge.minimum_tradable_horizon_bars is None
    assert no_edge.status is CostGateStatus.REJECT_COST_DOMINATED

    stale_schedule = _schedule()
    future_schedule = CostSchedule(
        stale_schedule.schedule_id, stale_schedule.market, stale_schedule.instrument_class,
        date(2027, 1, 1), None, stale_schedule.variable_cost_bps_per_side,
        stale_schedule.maximum_fixed_fee_per_order_inr, stale_schedule.source_sha256,
    )
    assert estimate_cost_preflight(future_schedule, _concept()).status is CostGateStatus.INCOMPLETE_INPUTS
    assert estimate_cost_preflight(_schedule(scope=("BSE", "EQUITY")), _concept()).status is CostGateStatus.INCOMPLETE_INPUTS

    with pytest.raises(ValueError, match="explicitly cover"):
        _schedule(components=(("brokerage", 1.0),))
