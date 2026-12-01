"""Evidence-labeled execution shortfall against decision, touch, arrival and fill-model prices."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from collections.abc import Sequence

from financial_brain.forward_edge.execution import ExecResult
from financial_brain.forward_edge.market_events import EventKind, MarketEvent


class ExecutionShortfallError(ValueError):
    """Invalid order, quote or fill evidence for a shortfall report."""


@dataclass(frozen=True)
class ExecutionShortfallInput:
    side: str
    order_quantity: int
    filled_quantity: int
    decision_bid: Decimal
    decision_ask: Decimal
    arrival_bid: Decimal
    arrival_ask: Decimal
    observed_paper_fill: Decimal
    model_expected_fill: Decimal
    decision_quote_status: str  # OBSERVED, HYPOTHETICAL, UNKNOWN
    arrival_quote_status: str  # OBSERVED, HYPOTHETICAL, UNKNOWN
    paper_fill_model_id: str
    decision_at: datetime
    arrival_at: datetime
    fill_at: datetime


def report_execution_shortfall(data: ExecutionShortfallInput) -> dict[str, object]:
    """Report adverse-positive slippage against each reference and an additive bridge.

    Decision and arrival quote status are explicit inputs; a fill-model price is always
    labeled hypothetical. Metrics are quoted in basis points of decision midpoint.
    """
    if data.side not in {"BUY", "SELL"}:
        raise ExecutionShortfallError("side must be BUY or SELL")
    if (type(data.order_quantity) is not int or type(data.filled_quantity) is not int
            or data.order_quantity <= 0 or not 0 < data.filled_quantity <= data.order_quantity):
        raise ExecutionShortfallError("filled quantity must be positive and no greater than order quantity")
    if data.decision_quote_status not in {"OBSERVED", "HYPOTHETICAL", "UNKNOWN"}:
        raise ExecutionShortfallError("decision quote status must be explicit")
    if data.arrival_quote_status not in {"OBSERVED", "HYPOTHETICAL", "UNKNOWN"}:
        raise ExecutionShortfallError("arrival quote status must be explicit")
    if not data.paper_fill_model_id.strip():
        raise ExecutionShortfallError("paper fill model identity is required")
    timestamps = (data.decision_at, data.arrival_at, data.fill_at)
    if any(value.tzinfo is None for value in timestamps) or not data.decision_at <= data.arrival_at <= data.fill_at:
        raise ExecutionShortfallError("execution timestamps must be aware and causally ordered")
    prices = (data.decision_bid, data.decision_ask, data.arrival_bid, data.arrival_ask,
              data.observed_paper_fill, data.model_expected_fill)
    if any(not value.is_finite() for value in prices):
        raise ExecutionShortfallError("execution prices must be finite")
    if (min(data.decision_bid, data.arrival_bid) < 0
            or data.decision_ask < data.decision_bid
            or data.arrival_ask < data.arrival_bid
            or min(data.observed_paper_fill, data.model_expected_fill) <= 0):
        raise ExecutionShortfallError("quotes must be uncrossed and fills positive")
    decision_mid = (data.decision_bid + data.decision_ask) / Decimal(2)
    if decision_mid <= 0:
        raise ExecutionShortfallError("decision midpoint must be positive")
    decision_touch = data.decision_ask if data.side == "BUY" else data.decision_bid
    arrival_mid = (data.arrival_bid + data.arrival_ask) / Decimal(2)
    arrival_touch = data.arrival_ask if data.side == "BUY" else data.arrival_bid
    sign = Decimal(1) if data.side == "BUY" else Decimal(-1)

    def bp(price: Decimal, reference: Decimal) -> float:
        return float(sign * (price - reference) / decision_mid * Decimal(10_000))

    spread_crossing = bp(decision_touch, decision_mid)
    quote_movement = bp(arrival_touch, decision_touch)
    fill_vs_arrival = bp(data.observed_paper_fill, arrival_touch)
    decision_mid_shortfall = bp(data.observed_paper_fill, decision_mid)
    return {
        "side": data.side,
        "order_quantity": data.order_quantity,
        "filled_quantity": data.filled_quantity,
        "decision_mid": str(decision_mid),
        "decision_executable_touch": str(decision_touch),
        "arrival_mid": str(arrival_mid),
        "arrival_executable_touch": str(arrival_touch),
        "observed_paper_fill": str(data.observed_paper_fill),
        "model_expected_fill": str(data.model_expected_fill),
        "shortfall_bp_of_decision_mid": {
            "decision_mid_to_fill": decision_mid_shortfall,
            "decision_mid_to_touch": spread_crossing,
            "decision_touch_to_arrival_touch": quote_movement,
            "arrival_touch_to_observed_fill": fill_vs_arrival,
            "observed_fill_vs_paper_model": bp(data.observed_paper_fill, data.model_expected_fill),
        },
        "bridge_reconciles": abs(decision_mid_shortfall -
                                  (spread_crossing + quote_movement + fill_vs_arrival)) <= 1e-9,
        "reference_evidence": {
            "decision_quote": data.decision_quote_status,
            "arrival_quote": data.arrival_quote_status,
            "paper_fill": "OBSERVED_SIMULATOR_RESULT",
            "paper_fill_model": "HYPOTHETICAL_MODEL_REFERENCE",
        },
        "hypothetical_references": [name for name, status in (
            ("DECISION_QUOTE", data.decision_quote_status),
            ("ARRIVAL_QUOTE", data.arrival_quote_status),
            ("PAPER_FILL_MODEL", "HYPOTHETICAL")) if status == "HYPOTHETICAL"],
        "unknown_references": [name for name, status in (
            ("DECISION_QUOTE", data.decision_quote_status),
            ("ARRIVAL_QUOTE", data.arrival_quote_status)) if status == "UNKNOWN"],
        "paper_fill_model_id": data.paper_fill_model_id,
        "timestamps": {"decision": data.decision_at.isoformat(),
                       "arrival": data.arrival_at.isoformat(), "fill": data.fill_at.isoformat()},
        "interpretation": "positive basis points are adverse; model comparison is not an observed market benchmark",
    }


def report_quote_evidenced_shortfall(
    *, side: str, order_quantity: int, decision_at: datetime,
    decision_quote: MarketEvent, arrival_quote_candidates: Sequence[MarketEvent],
    fill_result: ExecResult, fill_at: datetime, model_expected_fill: Decimal,
    paper_fill_model_id: str, modeled_latency: timedelta,
    maximum_quote_age: timedelta,
) -> dict[str, object]:
    """Build a shortfall report from point-in-time quote events and the selected fill receipt.

    The decision quote must already be locally available at the decision cutoff. The arrival
    benchmark is the earliest eligible quote in the supplied candidate set after modeled
    latency. The selected quote must match the quote provenance hash in the fill receipt.
    This function therefore never substitutes a future midpoint as the decision benchmark.
    Candidate-set completeness is not inferred; the report states that boundary explicitly.
    """
    decision = _aware(decision_at, "decision_at")
    filled_at = _aware(fill_at, "fill_at")
    if not isinstance(decision_quote, MarketEvent) or decision_quote.kind is not EventKind.QUOTE:
        raise ExecutionShortfallError("typed decision quote event is required")
    if (decision_quote.available_at > decision or decision_quote.event_time > decision
            or not decision_quote.evidence_id):
        raise ExecutionShortfallError("decision quote was not legally observable with evidence at decision time")
    if not isinstance(modeled_latency, timedelta) or modeled_latency < timedelta(0):
        raise ExecutionShortfallError("modeled latency must be non-negative")
    if not isinstance(maximum_quote_age, timedelta) or maximum_quote_age < timedelta(0):
        raise ExecutionShortfallError("maximum quote age must be non-negative")
    if decision - decision_quote.available_at > maximum_quote_age:
        raise ExecutionShortfallError("decision quote is stale at the decision cutoff")
    if not isinstance(fill_result, ExecResult) or fill_result.status not in {"FILLED", "PARTIAL"}:
        raise ExecutionShortfallError("a filled or partial simulator receipt is required")
    if (fill_result.filled_qty <= 0 or fill_result.avg_price is None
            or fill_result.quote_provenance_hash is None or fill_result.quote_available_utc is None):
        raise ExecutionShortfallError("fill receipt lacks selected quote provenance")

    cutoff = decision + modeled_latency
    candidates = tuple(event for event in arrival_quote_candidates
                       if isinstance(event, MarketEvent) and event.kind is EventKind.QUOTE
                       and event.instrument_id == decision_quote.instrument_id
                       and event.venue == decision_quote.venue
                       and event.available_at >= cutoff
                       and event.available_at <= fill_result.quote_available_utc
                       and event.evidence_id)
    if not candidates:
        raise ExecutionShortfallError("no evidenced arrival quote is available after modeled latency")
    arrival = min(candidates, key=lambda event: (event.available_at, event.event_id))
    if filled_at < fill_result.quote_available_utc or filled_at < arrival.available_at:
        raise ExecutionShortfallError("fill precedes its arrival quote availability")
    if filled_at - arrival.available_at > maximum_quote_age:
        raise ExecutionShortfallError("arrival quote is stale at fill time")
    if (fill_result.quote_provenance_hash != _execution_quote_hash(arrival)
            or fill_result.quote_source != arrival.source
            or fill_result.quote_exchange != arrival.venue
            or fill_result.quote_event_id != arrival.event_id
            or fill_result.quote_evidence_id != arrival.evidence_id):
        raise ExecutionShortfallError("fill receipt does not match the selected arrival quote evidence")
    if not 0 < fill_result.filled_qty <= order_quantity:
        raise ExecutionShortfallError("fill receipt quantity is invalid for the requested order")

    decision_bid, decision_ask = _quote_prices(decision_quote)
    arrival_bid, arrival_ask = _quote_prices(arrival)
    base = report_execution_shortfall(ExecutionShortfallInput(
        side=side, order_quantity=order_quantity, filled_quantity=fill_result.filled_qty,
        decision_bid=decision_bid, decision_ask=decision_ask,
        arrival_bid=arrival_bid, arrival_ask=arrival_ask,
        observed_paper_fill=fill_result.avg_price,
        model_expected_fill=model_expected_fill,
        decision_quote_status="OBSERVED", arrival_quote_status="OBSERVED",
        paper_fill_model_id=paper_fill_model_id, decision_at=decision,
        arrival_at=arrival.available_at, fill_at=filled_at,
    ))
    result: dict[str, object] = {
        **base,
        "decision_quote_event_id": decision_quote.event_id,
        "decision_quote_sha256": decision_quote.sha256(),
        "decision_quote_evidence_id": decision_quote.evidence_id,
        "decision_quote_available_at_utc": decision_quote.available_at.isoformat(),
        "arrival_quote_event_id": arrival.event_id,
        "arrival_quote_sha256": arrival.sha256(),
        "arrival_quote_evidence_id": arrival.evidence_id,
        "arrival_quote_available_at_utc": arrival.available_at.isoformat(),
        "fill_at_utc": filled_at.isoformat(),
        "arrival_quote_selection": "EARLIEST_ELIGIBLE_IN_PROVIDED_CANDIDATE_SET",
        "candidate_set_completeness": "NOT_INFERRED",
        "fill_receipt": fill_result.as_dict(),
        "modeled_latency_seconds": modeled_latency.total_seconds(),
        "quote_window_claim": "POINT_IN_TIME_EVENTS_ONLY; NO_FUTURE_MIDPOINT_USED_AS_DECISION_REFERENCE",
    }
    result["evidence_sha256"] = hashlib.sha256(json.dumps(
        result, sort_keys=True, separators=(",", ":"), default=_json_default,
        allow_nan=False).encode("utf-8")).hexdigest()
    return result


def _quote_prices(event: MarketEvent) -> tuple[Decimal, Decimal]:
    try:
        bid = Decimal(str(event.payload["bid"]))
        ask = Decimal(str(event.payload["ask"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ExecutionShortfallError("quote event does not contain decimal bid and ask") from exc
    if not bid.is_finite() or not ask.is_finite() or bid <= 0 or ask < bid:
        raise ExecutionShortfallError("quote event has invalid or crossed prices")
    return bid, ask


def _execution_quote_hash(event: MarketEvent) -> str:
    bid, ask = _quote_prices(event)
    body = {
        "available_utc": event.available_at.astimezone(timezone.utc).isoformat(),
        "bid": str(bid), "ask": str(ask),
        "bid_qty": int(event.payload.get("bid_quantity", 0)),
        "ask_qty": int(event.payload.get("ask_quantity", 0)),
        "source": event.source, "exchange": event.venue,
        "event_id": event.event_id,
        "evidence_id": event.evidence_id,
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ExecutionShortfallError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"unsupported evidence value: {type(value).__name__}")
