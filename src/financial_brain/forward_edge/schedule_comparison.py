"""Matched-session TWAP/VWAP simulation comparison with explicit proxy limits."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import numpy as np

from financial_brain.execution.algos import Day, Order
from financial_brain.research.execution_compare import compare_execution


class ScheduleComparisonError(ValueError):
    """Matched execution comparison inputs are incomplete or invalid."""


@dataclass(frozen=True, slots=True)
class ScheduleSession:
    session: date
    instrument_id: str
    day: Day
    order: Order
    fee_bp: float
    source_sha256: str


def _input_digest(session: ScheduleSession) -> str:
    arrays = {}
    for name in ("m", "o", "h", "l", "c", "v", "curve"):
        value = np.asarray(getattr(session.day, name))
        arrays[name] = {"dtype": value.dtype.str, "shape": list(value.shape),
                        "values": value.tolist()}
    payload = {
        "session": session.session.isoformat(), "instrument_id": session.instrument_id,
        "arrays": arrays,
        "sigma_d": session.day.sigma_d, "half_spread": session.day.hs,
        "order": {"quantity": session.order.qty, "start": session.order.start,
                  "end": session.order.end}, "fee_bp": session.fee_bp,
        "source_sha256": session.source_sha256,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()


def compare_twap_vwap_sessions(*, sessions: tuple[ScheduleSession, ...], seed: int = 7,
                               minimum_sessions: int = 1) -> dict[str, Any]:
    """Compare existing TWAP and VWAP simulators on exactly matched buy orders.

    Each pair uses identical minute OHLCV proxy bars, expected volume curve, parent
    quantity/window, arrival price, fee assumption and random seed. Residual quantity is
    left unfilled; no end-of-window forced completion is assumed. This is not a quote/depth
    replay and does not establish a generally superior schedule.
    """
    if (not sessions or type(seed) is not int or type(minimum_sessions) is not int
            or minimum_sessions < 1 or len(sessions) < minimum_sessions):
        raise ScheduleComparisonError("a sufficient non-empty session cohort and integer seed are required")
    if any(not isinstance(row.session, date) or isinstance(row.session, datetime) for row in sessions):
        raise ScheduleComparisonError("session keys must be calendar dates")
    ordered = tuple(sorted(sessions, key=lambda row: row.session))
    dates = tuple(row.session for row in ordered)
    if len(set(dates)) != len(dates) or dates != tuple(sessions[i].session for i in range(len(sessions))):
        raise ScheduleComparisonError("sessions must be unique and chronologically ordered")
    session_rows: list[dict[str, Any]] = []
    deltas: list[float] = []
    twap_costs: list[float] = []
    vwap_costs: list[float] = []
    for row in sessions:
        if (not row.instrument_id.strip() or not math.isfinite(row.fee_bp) or row.fee_bp < 0
                or len(row.source_sha256) != 64
                or any(char not in "0123456789abcdef" for char in row.source_sha256)
                or not math.isfinite(row.order.qty) or row.order.qty <= 0
                or type(row.order.start) is not int or type(row.order.end) is not int
                or row.order.start < 0 or row.order.end < row.order.start
                or row.order.end >= len(row.day.o)):
            raise ScheduleComparisonError("session, source, fee or parent order is invalid")
        arrays = (row.day.m, row.day.o, row.day.h, row.day.l, row.day.c, row.day.v, row.day.curve)
        if (any(len(values) != len(row.day.o) for values in arrays)
                or any(not np.isfinite(values).all() for values in arrays)
                or (row.day.v < 0).any() or (row.day.curve < 0).any()
                or row.day.curve.sum() <= 0 or not math.isfinite(row.day.hs)
                or row.day.hs < 0 or not math.isfinite(row.day.sigma_d) or row.day.sigma_d < 0):
            raise ScheduleComparisonError("minute-bar session or expected-volume curve is invalid")
        result = compare_execution(row.day, row.order, fee_bp=row.fee_bp, seed=seed,
                                  force_completion=False)
        by_policy = {item["policy"]: item for item in result}
        twap, vwap = by_policy["twap"], by_policy["vwap"]
        arrival = float(row.day.o[row.order.start])
        if twap["arrival_price"] != vwap["arrival_price"] or twap["arrival_price"] != arrival:
            raise ScheduleComparisonError("paired schedules did not share an identical arrival price")
        twap_cost, vwap_cost = twap["all_in_cost_bp"], vwap["all_in_cost_bp"]
        if twap_cost is not None and vwap_cost is not None:
            twap_costs.append(twap_cost)
            vwap_costs.append(vwap_cost)
            deltas.append(twap_cost - vwap_cost)
        session_rows.append({
            "session": row.session.isoformat(), "instrument_id": row.instrument_id,
            "source_sha256": row.source_sha256,
            "input_sha256": _input_digest(row), "arrival_price": arrival,
            "parent_quantity": row.order.qty, "window": [row.order.start, row.order.end],
            "fee_bp": row.fee_bp, "same_market_inputs": True,
            "window_volume": float(np.asarray(row.day.v[row.order.start:row.order.end + 1]).sum()),
            "expected_volume_share": float(np.asarray(row.day.curve[row.order.start:row.order.end + 1]).sum()),
            "twap": twap, "vwap": vwap,
        })
    comparisons = len(deltas)
    summary = {
        "paired_session_count": len(session_rows), "cost_comparable_session_count": comparisons,
        "mean_twap_all_in_cost_bp": float(np.mean(twap_costs)) if twap_costs else None,
        "mean_vwap_all_in_cost_bp": float(np.mean(vwap_costs)) if vwap_costs else None,
        "mean_twap_minus_vwap_cost_bp": float(np.mean(deltas)) if deltas else None,
        "twap_lower_cost_sessions": int(sum(value < 0 for value in deltas)),
        "vwap_lower_cost_sessions": int(sum(value > 0 for value in deltas)),
        "equal_cost_sessions": int(sum(value == 0 for value in deltas)),
        "no_cost_comparable_sessions": len(session_rows) - comparisons,
        "winner_declared": False,
    }
    body: dict[str, Any] = {
        "schema": "fb.matched-twap-vwap-comparison.v1", "sessions": session_rows,
        "summary": summary, "seed": seed, "force_completion": False,
        "evidence_class": "SIMULATED_MINUTE_OHLCV_PROXY",
        "assumptions": ["same arrival, minute OHLCV, volume curve, parent order, fee and seed per pair",
                        "buy-side orders only; the existing simulator does not model sell-side schedules",
                        "residual quantities remain unfilled and are reported",
                        "minute OHLCV and half-spread/impact are proxies, not historical quote/depth replay",
                        "no schedule is assumed universally superior"],
        "promotion_inference_allowed": False,
    }
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return body
