"""After-cost break-even execution capacity for a strategy candidate."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class BreakEvenError(ValueError):
    """Break-even cost evidence is invalid or not comparable with the candidate."""


class BreakEvenStatus(StrEnum):
    EXECUTION_FEASIBLE = "EXECUTION_FEASIBLE"
    EXECUTION_UNATTAINABLE = "EXECUTION_UNATTAINABLE"
    INCONCLUSIVE = "INCONCLUSIVE"


def _finite(value: float, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise BreakEvenError(f"{name} must be finite")


def _sha(value: str, name: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise BreakEvenError(f"{name} must be lowercase SHA-256")


def _aware(value: datetime, name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise BreakEvenError(f"{name} must be timezone-aware")


@dataclass(frozen=True, slots=True)
class ExecutionCostObservation:
    instrument_id: str
    observed_at: datetime
    received_at: datetime
    notional_inr: float
    participation_rate: float
    round_trip_spread_bps: float
    round_trip_slippage_bps: float
    market_impact_bps: float

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, str) or not self.instrument_id.strip():
            raise BreakEvenError("execution cost observation needs an instrument ID")
        _aware(self.observed_at, "market observation time")
        _aware(self.received_at, "market-data receipt time")
        if self.received_at < self.observed_at:
            raise BreakEvenError("market-data receipt cannot precede the quote observation")
        for value, name in ((self.notional_inr, "observed notional"),
                            (self.participation_rate, "participation rate"),
                            (self.round_trip_spread_bps, "round-trip spread"),
                            (self.round_trip_slippage_bps, "round-trip slippage"),
                            (self.market_impact_bps, "market impact")):
            _finite(value, name)
        if self.notional_inr <= 0 or not 0 < self.participation_rate <= 1:
            raise BreakEvenError("observed notional and participation must be positive and bounded")
        if min(self.round_trip_spread_bps, self.round_trip_slippage_bps, self.market_impact_bps) < 0:
            raise BreakEvenError("spread, slippage, and market impact costs cannot be negative")


@dataclass(frozen=True, slots=True)
class BreakEvenReport:
    candidate_id: str
    instrument_id: str
    status: BreakEvenStatus
    target_notional_inr: float
    expected_gross_alpha_bps: float
    fixed_fee_bps: float
    statutory_charge_bps: float
    borrow_or_carry_bps: float
    target_minimum_net_alpha_bps: float
    maximum_tolerable_variable_execution_cost_bps: float
    measured_variable_execution_cost_p90_bps: float | None
    break_even_fixed_fee_bps_at_p90: float | None
    expected_all_in_cost_p90_inr: float | None
    expected_net_alpha_p90_inr: float | None
    sample_count: int
    eligible_sample_count: int
    observation_manifest_sha256: str
    cost_model_sha256: str
    report_sha256: str

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.strategy_break_even_execution.v1",
            "candidate_id": self.candidate_id, "instrument_id": self.instrument_id,
            "status": self.status.value, "target_notional_inr": self.target_notional_inr,
            "expected_gross_alpha_bps": self.expected_gross_alpha_bps,
            "fixed_fee_bps": self.fixed_fee_bps, "statutory_charge_bps": self.statutory_charge_bps,
            "borrow_or_carry_bps": self.borrow_or_carry_bps,
            "target_minimum_net_alpha_bps": self.target_minimum_net_alpha_bps,
            "maximum_tolerable_variable_execution_cost_bps": self.maximum_tolerable_variable_execution_cost_bps,
            "measured_variable_execution_cost_p90_bps": self.measured_variable_execution_cost_p90_bps,
            "break_even_fixed_fee_bps_at_p90": self.break_even_fixed_fee_bps_at_p90,
            "expected_all_in_cost_p90_inr": self.expected_all_in_cost_p90_inr,
            "expected_net_alpha_p90_inr": self.expected_net_alpha_p90_inr,
            "sample_count": self.sample_count, "eligible_sample_count": self.eligible_sample_count,
            "observation_manifest_sha256": self.observation_manifest_sha256,
            "cost_model_sha256": self.cost_model_sha256,
        }

    def verify_hash(self) -> bool:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest() == self.report_sha256


def _nearest_rank(values: tuple[float, ...], quantile: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(quantile * len(ordered)) - 1)]


def evaluate_execution_break_even(
    *,
    candidate_id: str,
    instrument_id: str,
    as_of: datetime,
    target_notional_inr: float,
    expected_gross_alpha_bps: float,
    fixed_fee_bps: float,
    statutory_charge_bps: float,
    borrow_or_carry_bps: float,
    target_minimum_net_alpha_bps: float,
    observations: tuple[ExecutionCostObservation, ...],
    observation_manifest_sha256: str,
    gross_alpha_evidence_sha256: str,
    cost_model_sha256: str,
    maximum_participation_rate: float = 0.05,
    notional_match_tolerance: float = 0.10,
    maximum_quote_latency_seconds: float = 30.0,
    quantile: float = 0.90,
    minimum_observations: int = 30,
) -> BreakEvenReport:
    """Compute the maximum tolerable spread/slippage/impact and reject unattainable costs.

    All cost terms are round-trip basis points of traded notional. Quote samples are
    restricted to the requested instrument, size band, participation ceiling and as-of
    freshness so the break-even decision does not extrapolate from incomparable liquidity.
    """
    for text_value, name in ((candidate_id, "candidate ID"), (instrument_id, "instrument ID")):
        if not isinstance(text_value, str) or not text_value.strip():
            raise BreakEvenError(f"{name} is required")
    _aware(as_of, "cost evidence cutoff")
    for number, name in ((target_notional_inr, "target notional"),
                        (expected_gross_alpha_bps, "expected gross alpha"),
                        (fixed_fee_bps, "fixed fee"),
                        (statutory_charge_bps, "statutory charges"),
                        (borrow_or_carry_bps, "borrow or carry"),
                        (target_minimum_net_alpha_bps, "minimum net alpha"),
                        (maximum_participation_rate, "maximum participation"),
                        (notional_match_tolerance, "notional matching tolerance"),
                        (maximum_quote_latency_seconds, "maximum quote latency"),
                        (quantile, "execution cost quantile")):
        _finite(number, name)
    if target_notional_inr <= 0 or expected_gross_alpha_bps <= 0:
        raise BreakEvenError("target notional and expected gross alpha must be positive")
    if min(fixed_fee_bps, statutory_charge_bps, borrow_or_carry_bps,
           target_minimum_net_alpha_bps) < 0:
        raise BreakEvenError("declared fees, carry, and minimum net alpha cannot be negative")
    if (not 0 < maximum_participation_rate <= 1 or not 0 <= notional_match_tolerance < 1
            or maximum_quote_latency_seconds <= 0 or not 0.5 < quantile < 1):
        raise BreakEvenError("execution evidence matching limits are invalid")
    if type(minimum_observations) is not int or minimum_observations < 3:
        raise BreakEvenError("minimum observations must be an integer of at least three")
    for hash_value, name in ((observation_manifest_sha256, "observation manifest hash"),
                        (gross_alpha_evidence_sha256, "gross alpha evidence hash"),
                        (cost_model_sha256, "cost model hash")):
        _sha(hash_value, name)
    if not isinstance(observations, tuple) or any(not isinstance(row, ExecutionCostObservation)
                                                  for row in observations):
        raise BreakEvenError("market execution evidence must be a typed immutable tuple")
    if any(row.received_at > as_of or row.observed_at > as_of for row in observations):
        raise BreakEvenError("market quote evidence arrived after the frozen cutoff")
    all_in_fixed = fixed_fee_bps + statutory_charge_bps + borrow_or_carry_bps
    execution_cap = expected_gross_alpha_bps - all_in_fixed - target_minimum_net_alpha_bps
    eligible = tuple(row for row in observations
        if row.instrument_id == instrument_id
        and row.participation_rate <= maximum_participation_rate
        and abs(row.notional_inr / target_notional_inr - 1) <= notional_match_tolerance
        and (row.received_at - row.observed_at).total_seconds() <= maximum_quote_latency_seconds)
    variable_costs = tuple(row.round_trip_spread_bps + row.round_trip_slippage_bps
                           + row.market_impact_bps for row in eligible)
    measured_p90 = _nearest_rank(variable_costs, quantile) if variable_costs else None
    fee_breakeven = (expected_gross_alpha_bps - statutory_charge_bps - borrow_or_carry_bps
                     - measured_p90 - target_minimum_net_alpha_bps) if measured_p90 is not None else None
    all_in_cost = (all_in_fixed + measured_p90) * target_notional_inr / 10_000 if measured_p90 is not None else None
    expected_net_inr = (expected_gross_alpha_bps - all_in_fixed - measured_p90) * target_notional_inr / 10_000 \
        if measured_p90 is not None else None
    if execution_cap <= 0:
        status = BreakEvenStatus.EXECUTION_UNATTAINABLE
    elif len(eligible) < minimum_observations:
        status = BreakEvenStatus.INCONCLUSIVE
    elif measured_p90 is not None and measured_p90 <= execution_cap:
        status = BreakEvenStatus.EXECUTION_FEASIBLE
    else:
        status = BreakEvenStatus.EXECUTION_UNATTAINABLE
    report = BreakEvenReport(candidate_id, instrument_id, status, target_notional_inr,
        expected_gross_alpha_bps, fixed_fee_bps, statutory_charge_bps, borrow_or_carry_bps,
        target_minimum_net_alpha_bps, execution_cap, measured_p90, fee_breakeven,
        all_in_cost, expected_net_inr, len(observations), len(eligible),
        observation_manifest_sha256, cost_model_sha256, "")
    report_hash = hashlib.sha256(json.dumps(report.body(), sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return BreakEvenReport(report.candidate_id, report.instrument_id, report.status,
        report.target_notional_inr, report.expected_gross_alpha_bps, report.fixed_fee_bps,
        report.statutory_charge_bps, report.borrow_or_carry_bps,
        report.target_minimum_net_alpha_bps, report.maximum_tolerable_variable_execution_cost_bps,
        report.measured_variable_execution_cost_p90_bps, report.break_even_fixed_fee_bps_at_p90,
        report.expected_all_in_cost_p90_inr, report.expected_net_alpha_p90_inr,
        report.sample_count, report.eligible_sample_count, report.observation_manifest_sha256,
        report.cost_model_sha256, report_hash)


__all__ = ["BreakEvenError", "BreakEvenReport", "BreakEvenStatus", "ExecutionCostObservation",
           "evaluate_execution_break_even"]
