"""Matched quote replay of a marketable-limit baseline and passive-then-marketable policy."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from financial_brain.forward_edge import execution as X


class MatchedExecutionError(ValueError):
    """Matched execution replay cannot be evaluated from supplied evidence."""


@dataclass(frozen=True, slots=True)
class MatchedExecutionSession:
    session: date
    instrument: str
    intent: X.OrderIntent
    quotes: tuple[X.Quote, ...]
    trades: tuple[tuple[datetime, Decimal, int], ...]
    latency: timedelta
    passive_window: timedelta
    fee_bps: Decimal
    adverse_selection_bps: Decimal
    source_sha256: str
    max_quote_wait: timedelta = timedelta(seconds=5)


def _quote_fingerprint(quote: X.Quote) -> dict[str, Any]:
    return {"available_utc": quote.available_utc.astimezone(timezone.utc).isoformat(),
            "bid": str(quote.bid), "ask": str(quote.ask), "bid_qty": quote.bid_qty,
            "ask_qty": quote.ask_qty, "source": quote.source, "exchange": quote.exchange,
            "event_id": quote.event_id, "evidence_id": quote.evidence_id}


def _result_cost(*, result: X.ExecResult, side: str, arrival: Decimal,
                 fee_bps: Decimal, requested_quantity: int) -> dict[str, Any]:
    filled = result.filled_qty
    if filled <= 0 or result.avg_price is None:
        return {**result.as_dict(), "requested_quantity": requested_quantity,
                "unfilled_quantity": requested_quantity, "filled_ratio": 0.0,
                "filled_notional": "0", "fee_cost": "0",
                "shortfall_cost": None, "all_in_cost": None, "all_in_cost_bps_per_filled_notional": None}
    sign = Decimal(1) if side == "BUY" else Decimal(-1)
    shortfall = (result.avg_price - arrival) * Decimal(filled) * sign
    notional = result.avg_price * Decimal(filled)
    fee = notional * fee_bps / Decimal(10_000)
    all_in = shortfall + fee
    basis = notional
    return {**result.as_dict(), "requested_quantity": requested_quantity,
            "unfilled_quantity": requested_quantity - filled,
            "filled_ratio": filled / requested_quantity,
            "filled_notional": str(notional), "fee_cost": str(fee),
            "shortfall_cost": str(shortfall), "all_in_cost": str(all_in),
            "all_in_cost_bps_per_filled_notional": str(all_in / basis * Decimal(10_000))}


def _validate(row: MatchedExecutionSession) -> None:
    if (not isinstance(row.session, date) or isinstance(row.session, datetime)
            or not row.instrument.strip() or row.intent.instrument != row.instrument
            or row.intent.side not in {"BUY", "SELL"}
            or type(row.intent.quantity) is not int or row.intent.quantity < 1
            or not isinstance(row.intent.tick, Decimal) or row.intent.tick <= 0
            or not isinstance(row.latency, timedelta) or row.latency < timedelta(0)
            or not isinstance(row.passive_window, timedelta) or row.passive_window <= timedelta(0)
            or not isinstance(row.max_quote_wait, timedelta) or row.max_quote_wait <= timedelta(0)
            or not isinstance(row.fee_bps, Decimal) or not isinstance(row.adverse_selection_bps, Decimal)
            or not row.fee_bps.is_finite() or row.fee_bps < 0
            or not row.adverse_selection_bps.is_finite() or row.adverse_selection_bps < 0
            or not isinstance(row.source_sha256, str) or len(row.source_sha256) != 64
            or any(char not in "0123456789abcdef" for char in row.source_sha256)):
        raise MatchedExecutionError("session, instrument, timing, fee or source evidence is invalid")
    if row.intent.limit is not None and (not isinstance(row.intent.limit, Decimal)
                                         or not row.intent.limit.is_finite()
                                         or row.intent.limit <= 0):
        raise MatchedExecutionError("an optional parent limit must be finite and positive")
    for quote in row.quotes:
        if (not isinstance(quote.bid, Decimal) or not isinstance(quote.ask, Decimal)
                or type(quote.bid_qty) is not int or type(quote.ask_qty) is not int):
            raise MatchedExecutionError("quotes require Decimal prices and integer displayed sizes")
        try:
            X._aware(quote.available_utc)
        except X.ExecutionError as exc:
            raise MatchedExecutionError("all quote clocks must be timezone-aware") from exc
        if (quote.bid <= 0 or quote.ask < quote.bid or quote.bid_qty < 0 or quote.ask_qty < 0
                or not quote.bid.is_finite() or not quote.ask.is_finite()):
            raise MatchedExecutionError("quotes require finite uncrossed prices and non-negative visible size")
    for timestamp, price, quantity in row.trades:
        if not isinstance(timestamp, datetime) or not isinstance(price, Decimal):
            raise MatchedExecutionError("trade timestamps and prices must be datetime and Decimal values")
        try:
            X._aware(timestamp)
        except X.ExecutionError as exc:
            raise MatchedExecutionError("all trade clocks must be timezone-aware") from exc
        if not price.is_finite() or price <= 0 or type(quantity) is not int or quantity < 0:
            raise MatchedExecutionError("trade evidence requires finite prices and non-negative integer quantities")


def _passive_then_marketable(row: MatchedExecutionSession, arrival_quote: X.Quote) -> X.ExecResult:
    side = row.intent.side
    passive_price = arrival_quote.bid if side == "BUY" else arrival_quote.ask
    cutoff = X._aware(arrival_quote.available_utc) + row.passive_window
    eligible_start = max(X._aware(row.intent.decision_utc) + row.latency,
                         X._aware(arrival_quote.available_utc))
    eligible_trades = tuple((time, price, quantity) for time, price, quantity in row.trades
                            if X._aware(time) >= eligible_start
                            and X._aware(time) < cutoff)
    passive = X.passive_limit(
        X.OrderIntent(row.intent.instrument, side, row.intent.quantity, row.intent.decision_utc,
                      row.intent.tick, passive_price), list(eligible_trades), row.latency)
    if passive.filled_qty:
        passive = X.apply_adverse_selection(passive, side, row.adverse_selection_bps)
    remaining = row.intent.quantity - passive.filled_qty
    if remaining <= 0:
        return passive
    fallback_decision = cutoff - row.latency
    fallback_intent = X.OrderIntent(row.intent.instrument, side, remaining, fallback_decision,
                                     row.intent.tick, row.intent.limit)
    fallback_quotes = [q for q in row.quotes if cutoff <= X._aware(q.available_utc)
                       <= cutoff + row.max_quote_wait]
    fallback = X.marketable_limit(fallback_intent, fallback_quotes, row.latency)
    total_fill = passive.filled_qty + fallback.filled_qty
    if total_fill == 0:
        reason = f"PASSIVE_{passive.reason}+FALLBACK_{fallback.reason}"
        return X.ExecResult("MISSED", 0, None, reason, queue_position_known=False)
    total_value = ((passive.avg_price or Decimal(0)) * passive.filled_qty
                   + (fallback.avg_price or Decimal(0)) * fallback.filled_qty)
    avg = (total_value / total_fill).quantize(Decimal("0.0001"))
    status = "FILLED" if total_fill == row.intent.quantity else "PARTIAL"
    quote_hash = hashlib.sha256("".join(sorted(
        value for value in (passive.quote_provenance_hash, fallback.quote_provenance_hash) if value
    )).encode()).hexdigest() if passive.quote_provenance_hash or fallback.quote_provenance_hash else None
    return X.ExecResult(status, total_fill, avg,
                        f"PASSIVE_{passive.status}+FALLBACK_{fallback.status}",
                        fidelity="SIMULATED_QUOTE", queue_position_known=False,
                        quote_provenance_hash=quote_hash,
                        quote_available_utc=fallback.quote_available_utc or passive.quote_available_utc,
                        quote_source=fallback.quote_source or passive.quote_source,
                        quote_exchange=fallback.quote_exchange or passive.quote_exchange,
                        quote_event_id=fallback.quote_event_id or passive.quote_event_id,
                        quote_evidence_id=fallback.quote_evidence_id or passive.quote_evidence_id)


def compare_matched_execution_sessions(*, sessions: tuple[MatchedExecutionSession, ...]
                                       ) -> dict[str, Any]:
    """Compare at-touch marketable-limit with passive-then-marketable on identical quote streams.

    The dynamic schedule is a fixed passive window, then one marketable fallback attempt.
    Passive queue position is unknown and its trade-through fill model is optimistic; results
    are simulation only. Partial/no fills remain visible and cannot be ranked as cheap wins.
    """
    if not sessions:
        raise MatchedExecutionError("at least one matched session is required")
    for row in sessions:
        _validate(row)
    ordered = tuple(sorted(sessions, key=lambda row: (row.session, row.instrument)))
    keys = tuple((row.session, row.instrument) for row in ordered)
    if keys != tuple((row.session, row.instrument) for row in sessions) or len(set(keys)) != len(keys):
        raise MatchedExecutionError("sessions must have unique instrument/date keys in chronological order")
    outputs = []
    deltas = []
    for row in sessions:
        quotes = list(row.quotes)
        eligible_at = X._aware(row.intent.decision_utc) + row.latency
        baseline_quotes = [q for q in quotes if eligible_at <= X._aware(q.available_utc)
                           <= eligible_at + row.max_quote_wait]
        first = X.earliest_quote(baseline_quotes, row.intent.decision_utc, row.latency)
        baseline = X.marketable_limit(row.intent, baseline_quotes, row.latency)
        if first is None:
            dynamic = X.ExecResult("MISSED", 0, None, "NO_QUOTE_AFTER_LATENCY", queue_position_known=False)
            arrival = None
        else:
            arrival = first.ask if row.intent.side == "BUY" else first.bid
            dynamic = _passive_then_marketable(row, first)
        baseline_cost = _result_cost(result=baseline, side=row.intent.side,
                                     arrival=arrival or Decimal(0), fee_bps=row.fee_bps,
                                     requested_quantity=row.intent.quantity)
        dynamic_cost = _result_cost(result=dynamic, side=row.intent.side,
                                    arrival=arrival or Decimal(0), fee_bps=row.fee_bps,
                                    requested_quantity=row.intent.quantity)
        comparable = bool(arrival is not None and baseline.filled_qty > 0 and dynamic.filled_qty > 0)
        delta = None
        if comparable:
            base_value = Decimal(str(baseline_cost["all_in_cost_bps_per_filled_notional"]))
            dynamic_value = Decimal(str(dynamic_cost["all_in_cost_bps_per_filled_notional"]))
            delta = str(dynamic_value - base_value)
            deltas.append(dynamic_value - base_value)
        input_payload = {"session": row.session.isoformat(), "instrument": row.instrument,
                         "source_sha256": row.source_sha256,
                         "quotes": [_quote_fingerprint(q) for q in sorted(row.quotes,
                             key=lambda q: X._aware(q.available_utc))],
                         "trades": [[X._aware(ts).isoformat(), str(price), qty]
                                    for ts, price, qty in row.trades],
                         "decision_utc": X._aware(row.intent.decision_utc).isoformat(),
                         "side": row.intent.side, "quantity": row.intent.quantity,
                         "tick": str(row.intent.tick), "limit": str(row.intent.limit) if row.intent.limit else None,
                         "latency_ms": int(row.latency.total_seconds() * 1000),
                         "passive_window_ms": int(row.passive_window.total_seconds() * 1000),
                         "max_quote_wait_ms": int(row.max_quote_wait.total_seconds() * 1000),
                         "fee_bps": str(row.fee_bps), "adverse_selection_bps": str(row.adverse_selection_bps)}
        input_hash = hashlib.sha256(json.dumps(input_payload, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        outputs.append({"session": row.session.isoformat(), "instrument": row.instrument,
                        "input_sha256": input_hash, "source_sha256": row.source_sha256,
                        "arrival_quote_sha256": hashlib.sha256(json.dumps(
                            _quote_fingerprint(first), sort_keys=True, separators=(",", ":"),
                            allow_nan=False).encode()).hexdigest() if first else None,
                        "arrival_price": str(arrival) if arrival is not None else None,
                        "same_quotes_and_arrival": True,
                        "marketable_limit": baseline_cost, "passive_then_marketable": dynamic_cost,
                        "cost_comparable": comparable, "dynamic_minus_baseline_cost_bps": delta})
    body: dict[str, Any] = {
        "schema": "fb.matched-quote-execution-comparison.v1", "sessions": outputs,
        "summary": {"session_count": len(outputs),
                    "cost_comparable_count": len(deltas),
                    "mean_dynamic_minus_baseline_cost_bps": str(sum(deltas) / len(deltas)) if deltas else None,
                    "dynamic_lower_cost_count": int(sum(value < 0 for value in deltas)),
                    "baseline_lower_cost_count": int(sum(value > 0 for value in deltas)),
                    "equal_cost_count": int(sum(value == 0 for value in deltas)),
                    "winner_declared": False},
        "policies": {"baseline": "MARKETABLE_LIMIT_AT_FIRST_ELIGIBLE_QUOTE",
                     "dynamic": "PASSIVE_AT_TOUCH_THEN_ONE_MARKETABLE_FALLBACK"},
        "assumptions": ["same decision time and quote/trade observations per policy pair",
                        "same first eligible quote defines the arrival touch",
                        "passive trade-through fill assumes unknown queue position; optimistic upper-bound bias",
                        "one marketable fallback attempt; residual remains unfilled",
                        "fees are a single caller-supplied bps assumption, not an effective-dated India schedule",
                        "adverse-selection bps are a caller-supplied scenario, not calibrated evidence"],
        "evidence_class": "SIMULATED_QUOTE_REPLAY",
        "promotion_inference_allowed": False,
    }
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return body
