"""Matched bar-fill versus quote/tick replay audit with explicit uncertainty bounds."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any


class BarTickAuditError(ValueError):
    """Invalid or unmatched bar/tick execution evidence."""


@dataclass(frozen=True, slots=True)
class BarTickExecutionObservation:
    session: date
    instrument_id: str
    side: str
    requested_quantity: int
    arrival_price: Decimal
    bar_filled_quantity: int
    bar_average_price: Decimal | None
    tick_filled_quantity: int
    tick_average_price: Decimal | None
    bar_source_sha256: str
    tick_source_sha256: str
    tick_evidence_class: str
    explicit_fee_bps: Decimal = Decimal(0)


def _hash_ok(value: str) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(char in "0123456789abcdef" for char in value))


def _execution_cost(*, filled_quantity: int, average_price: Decimal | None,
                    side: str, arrival_price: Decimal, fee_bps: Decimal) -> Decimal:
    if filled_quantity == 0:
        return Decimal(0)
    if average_price is None:
        raise BarTickAuditError("filled executions require an average price")
    direction = Decimal(1) if side == "BUY" else Decimal(-1)
    shortfall = (average_price - arrival_price) * filled_quantity * direction
    fees = average_price * filled_quantity * fee_bps / Decimal(10_000)
    return shortfall + fees


def compare_bar_and_tick_executions(*, observations: tuple[BarTickExecutionObservation, ...],
                                    price_tolerance_bps: Decimal = Decimal("1")) -> dict[str, Any]:
    """Audit matched fill differences; uncertainty is the observed bar/tick cost envelope.

    Unfilled quantity is not assigned a fabricated execution price. Its disagreement is
    surfaced as a fill-rate range and classified separately from price/cost deviation.
    The maximum observed absolute cost difference is exposed as a conservative descriptive
    uncertainty buffer; it is not a confidence interval or evidence of future error bounds.
    """
    if (not observations or not isinstance(price_tolerance_bps, Decimal)
            or not price_tolerance_bps.is_finite() or price_tolerance_bps < 0):
        raise BarTickAuditError("observations and non-negative finite Decimal tolerance are required")
    if any(not isinstance(row.session, date) or isinstance(row.session, datetime)
           or not isinstance(row.instrument_id, str) for row in observations):
        raise BarTickAuditError("session keys must be calendar dates and instrument IDs must be strings")
    ordered = tuple(sorted(observations, key=lambda row: (row.session, row.instrument_id)))
    keys = tuple((row.session, row.instrument_id) for row in ordered)
    if keys != tuple((row.session, row.instrument_id) for row in observations) or len(set(keys)) != len(keys):
        raise BarTickAuditError("observations must be unique and ordered by session and instrument")
    rows: list[dict[str, Any]] = []
    absolute_differences: list[Decimal] = []
    conservative_costs: list[Decimal] = []
    classifications: dict[str, int] = {}
    for row in observations:
        if (not isinstance(row.session, date) or isinstance(row.session, datetime)
                or not row.instrument_id.strip() or row.side not in {"BUY", "SELL"}
                or type(row.requested_quantity) is not int or row.requested_quantity <= 0
                or not isinstance(row.arrival_price, Decimal) or not row.arrival_price.is_finite()
                or row.arrival_price <= 0
                or type(row.bar_filled_quantity) is not int
                or not 0 <= row.bar_filled_quantity <= row.requested_quantity
                or type(row.tick_filled_quantity) is not int
                or not 0 <= row.tick_filled_quantity <= row.requested_quantity
                or not _hash_ok(row.bar_source_sha256) or not _hash_ok(row.tick_source_sha256)
                or row.tick_evidence_class not in {"SIMULATED_QUOTE", "OBSERVED_BROKER"}
                or not isinstance(row.explicit_fee_bps, Decimal)
                or not row.explicit_fee_bps.is_finite() or row.explicit_fee_bps < 0):
            raise BarTickAuditError("execution keys, quantities, evidence or cost inputs are invalid")
        for filled, price in ((row.bar_filled_quantity, row.bar_average_price),
                              (row.tick_filled_quantity, row.tick_average_price)):
            if filled == 0 and price is not None:
                raise BarTickAuditError("no-fill observations cannot include an average execution price")
            if filled > 0 and (not isinstance(price, Decimal) or not price.is_finite() or price <= 0):
                raise BarTickAuditError("filled observations require a finite positive Decimal price")
        bar_cost = _execution_cost(filled_quantity=row.bar_filled_quantity,
                                   average_price=row.bar_average_price, side=row.side,
                                   arrival_price=row.arrival_price, fee_bps=row.explicit_fee_bps)
        tick_cost = _execution_cost(filled_quantity=row.tick_filled_quantity,
                                    average_price=row.tick_average_price, side=row.side,
                                    arrival_price=row.arrival_price, fee_bps=row.explicit_fee_bps)
        requested_notional = row.arrival_price * row.requested_quantity
        bar_cost_bps = bar_cost / requested_notional * Decimal(10_000)
        tick_cost_bps = tick_cost / requested_notional * Decimal(10_000)
        difference = tick_cost_bps - bar_cost_bps
        absolute_difference = abs(difference)
        absolute_differences.append(absolute_difference)
        conservative_cost = max(bar_cost_bps, tick_cost_bps)
        conservative_costs.append(conservative_cost)
        if row.tick_filled_quantity < row.bar_filled_quantity:
            classification = "BAR_OVERSTATES_FILL"
        elif row.tick_filled_quantity > row.bar_filled_quantity:
            classification = "BAR_UNDERSTATES_FILL"
        elif absolute_difference > price_tolerance_bps:
            classification = "PRICE_COST_DISCREPANCY"
        else:
            classification = "AGREES_WITHIN_TOLERANCE"
        classifications[classification] = classifications.get(classification, 0) + 1
        rows.append({
            "session": row.session.isoformat(), "instrument_id": row.instrument_id,
            "side": row.side, "requested_quantity": row.requested_quantity,
            "bar_filled_quantity": row.bar_filled_quantity,
            "tick_filled_quantity": row.tick_filled_quantity,
            "bar_fill_ratio": row.bar_filled_quantity / row.requested_quantity,
            "tick_fill_ratio": row.tick_filled_quantity / row.requested_quantity,
            "fill_ratio_difference": (row.tick_filled_quantity - row.bar_filled_quantity)
                                     / row.requested_quantity,
            "bar_average_price": str(row.bar_average_price) if row.bar_average_price is not None else None,
            "tick_average_price": str(row.tick_average_price) if row.tick_average_price is not None else None,
            "bar_execution_cost_bps_on_requested_notional": str(bar_cost_bps),
            "tick_execution_cost_bps_on_requested_notional": str(tick_cost_bps),
            "cost_difference_tick_minus_bar_bps": str(difference),
            "uncertainty_cost_interval_bps": [str(min(bar_cost_bps, tick_cost_bps)),
                                               str(max(bar_cost_bps, tick_cost_bps))],
            "classification": classification,
            "bar_evidence_class": "SIMULATED_BAR",
            "tick_evidence_class": row.tick_evidence_class,
            "bar_source_sha256": row.bar_source_sha256,
            "tick_source_sha256": row.tick_source_sha256,
        })
    body: dict[str, Any] = {
        "schema": "fb.bar-tick-execution-audit.v1", "observations": rows,
        "summary": {"matched_observation_count": len(rows),
                    "classification_counts": classifications,
                    "mean_absolute_cost_difference_bps": str(sum(absolute_differences)
                                                               / len(absolute_differences)),
                    "maximum_absolute_cost_difference_bps": str(max(absolute_differences)),
                    "conservative_observed_cost_upper_bound_bps": str(max(conservative_costs)),
                    "price_tolerance_bps": str(price_tolerance_bps)},
        "uncertainty_propagation": {
            "method": "OBSERVED_MATCHED_BAR_TICK_COST_ENVELOPE",
            "per_observation_cost_interval": "MIN_AND_MAX_OF_BAR_AND_TICK_COST_ON_REQUESTED_NOTIONAL",
            "descriptive_maximum_absolute_cost_difference_bps": str(max(absolute_differences)),
            "not_a_confidence_interval": True,
            "unfilled_quantity_price_imputed": False,
        },
        "limitations": ["ONLY_MATCHED_INPUT_SESSIONS_ARE_INCLUDED",
                        "BAR_AND_TICK_SOURCE_PROVENANCE_IS_CALLER_SUPPLIED",
                        "NO_FUTURE_ERROR_BOUND_OR_STRATEGY_PROMOTION_INFERENCE"],
        "promotion_inference_allowed": False,
    }
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return body
