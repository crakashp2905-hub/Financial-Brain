"""Matched-session net-return capacity curves with stationary-block confidence bands."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date, datetime

from financial_brain.forward_edge.bootstrap import DatedAlpha, stationary_block_bootstrap_mean


class CapacityCurveError(ValueError):
    """Capacity curve has missing, unaligned, or invalid session-level evidence."""


@dataclass(frozen=True, slots=True)
class CapacityCurveObservation:
    capacity_level_id: str
    target_notional_inr: float
    session: date
    capital_base_inr: float
    deployed_capital_inr: float
    market_participation: float
    gross_pnl_inr: float
    execution_cost_inr: float
    source_sha256: str
    evidence_class: str


def build_capacity_curve_with_intervals(*, observations: tuple[CapacityCurveObservation, ...],
                                        expected_block_length: float = 3.0,
                                        resamples: int = 2_000,
                                        confidence_level: float = 0.95,
                                        minimum_sessions: int = 20) -> dict[str, object]:
    """Estimate pointwise capacity bands from identical, complete session cohorts.

    Every capacity level must have exactly one row for each same session. A no-fill must
    be recorded explicitly with zero deployed capital/P&L/cost and an evidence hash;
    absent rows are rejected rather than treated as zero-return sessions.
    Net return is measured on capital base, while the curve reports mean deployed capital
    and market participation on the horizontal axes.
    """
    if (not observations or type(minimum_sessions) is not int or minimum_sessions < 2
            or type(resamples) is not int or resamples < 200
            or not math.isfinite(expected_block_length) or expected_block_length < 1
            or not math.isfinite(confidence_level) or not 0.5 < confidence_level < 1):
        raise CapacityCurveError("observations and valid bootstrap/sample-size policies are required")
    grouped: dict[str, list[CapacityCurveObservation]] = {}
    for row in observations:
        if (not row.capacity_level_id.strip() or not math.isfinite(row.target_notional_inr)
                or row.target_notional_inr <= 0 or not isinstance(row.session, date)
                or isinstance(row.session, datetime)
                or not math.isfinite(row.capital_base_inr) or row.capital_base_inr <= 0
                or not math.isfinite(row.deployed_capital_inr) or row.deployed_capital_inr < 0
                or row.deployed_capital_inr > row.capital_base_inr
                or not math.isfinite(row.market_participation)
                or not 0 <= row.market_participation <= 1
                or not math.isfinite(row.gross_pnl_inr) or not math.isfinite(row.execution_cost_inr)
                or row.execution_cost_inr < 0 or len(row.source_sha256) != 64
                or any(char not in "0123456789abcdef" for char in row.source_sha256)
                or row.evidence_class not in {"LIVE_OBSERVED", "BROKER_RECONCILED", "SIMULATED", "FIXTURE"}):
            raise CapacityCurveError("capacity observations contain invalid amounts, clocks or evidence")
        net_return = (row.gross_pnl_inr - row.execution_cost_inr) / row.capital_base_inr
        if net_return <= -1:
            raise CapacityCurveError("session net return cannot exhaust the capital base")
        if row.deployed_capital_inr == 0 and (row.gross_pnl_inr != 0 or row.execution_cost_inr != 0):
            raise CapacityCurveError("explicit no-fill rows must have zero P&L and execution cost")
        grouped.setdefault(row.capacity_level_id, []).append(row)
    if len(grouped) < 2:
        raise CapacityCurveError("at least two capacity levels are required for a curve")

    ordered_groups: list[tuple[str, float, list[CapacityCurveObservation]]] = []
    shared_sessions: tuple[date, ...] | None = None
    shared_capitals: tuple[float, ...] | None = None
    seen_notionals: set[float] = set()
    for level_id, rows in grouped.items():
        rows.sort(key=lambda row: row.session)
        if len({row.session for row in rows}) != len(rows):
            raise CapacityCurveError(f"{level_id} has duplicate observations for one session")
        sessions = tuple(row.session for row in rows)
        capitals = tuple(row.capital_base_inr for row in rows)
        if shared_sessions is None:
            shared_sessions, shared_capitals = sessions, capitals
        elif sessions != shared_sessions or capitals != shared_capitals:
            raise CapacityCurveError("every capacity level must share complete, identical sessions and capital base")
        if len(rows) < minimum_sessions:
            raise CapacityCurveError(f"{level_id} has {len(rows)} sessions; {minimum_sessions} required")
        target = rows[0].target_notional_inr
        if any(row.target_notional_inr != target for row in rows):
            raise CapacityCurveError(f"{level_id} target notional changes across the matched cohort")
        if target in seen_notionals:
            raise CapacityCurveError("capacity levels must have distinct target notionals")
        seen_notionals.add(target)
        ordered_groups.append((level_id, target, rows))
    ordered_groups.sort(key=lambda value: value[1])
    if any(left[1] >= right[1] for left, right in zip(ordered_groups, ordered_groups[1:])):
        raise CapacityCurveError("capacity targets must be strictly increasing")

    source_rows = [{"level_id": level, "session": row.session.isoformat(),
                    "source_sha256": row.source_sha256, "evidence_class": row.evidence_class}
                   for level, _target, rows in ordered_groups for row in rows]
    source_digest = hashlib.sha256(json.dumps(
        source_rows, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    seed = int(source_digest[:8], 16)
    points = []
    for index, (level_id, target, rows) in enumerate(ordered_groups):
        returns = tuple(DatedAlpha(row.session,
                                   (row.gross_pnl_inr - row.execution_cost_inr) / row.capital_base_inr)
                        for row in rows)
        interval = stationary_block_bootstrap_mean(
            returns, expected_block_length=min(expected_block_length, float(len(returns))),
            resamples=resamples, confidence_level=confidence_level, seed=seed + index)
        classes = sorted({row.evidence_class for row in rows})
        points.append({"capacity_level_id": level_id, "target_notional_inr": target,
                       "mean_deployed_capital_inr": sum(row.deployed_capital_inr for row in rows) / len(rows),
                       "mean_market_participation": sum(row.market_participation for row in rows) / len(rows),
                       "mean_net_return_on_capital": interval.mean_net_alpha,
                       "confidence_interval": {"level": confidence_level,
                                               "lower": interval.ci_lower,
                                               "upper": interval.ci_upper,
                                               "method": interval.method,
                                               "expected_block_length": interval.expected_block_length,
                                               "resamples": interval.resamples,
                                               "pointwise": True},
                       "session_count": interval.observations,
                       "no_fill_session_count": sum(row.deployed_capital_inr == 0 for row in rows),
                       "evidence_classes": classes,
                       "calibrated_from_observed_evidence": set(classes) <= {
                           "LIVE_OBSERVED", "BROKER_RECONCILED"}})
    body: dict[str, object] = {
        "schema": "fb.capacity-curve-with-intervals.v1", "points": points,
        "matched_sessions": [value.isoformat() for value in shared_sessions or ()],
        "capital_base_inr_by_session": list(shared_capitals or ()),
        "source_sha256": source_digest,
        "confidence_bands": "POINTWISE_STATIONARY_BLOCK_PERCENTILE_INTERVALS",
        "promotion_inference_allowed": False,
        "limitations": ["CALLER_SUPPLIED_MATCHED_SESSION_OBSERVATIONS",
                        "NO_MISSING_SESSION_IMPUTATION",
                        "POINTWISE_NOT_SIMULTANEOUS_BANDS",
                        "NO_PROMOTION_OR_LIVE_SIZE_AUTHORIZATION"],
    }
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return body
