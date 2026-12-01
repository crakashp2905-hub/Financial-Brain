"""Evidence-linked lifecycle reconciliation for issued index-option forecasts.

This view derives state from the immutable forecast issue, forward decision, OMS receipts,
accounting inventory and a currently executable option quote. It intentionally reports no
mark-to-market P&L: a last trade, stale quote, missing book or insufficient bid depth cannot
create a paper profit.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal, TYPE_CHECKING

from financial_brain.forward_edge.index_forecast_adapter import _verified_issue
from financial_brain.forward_edge.market_data import executable_quote
from financial_brain.forward_edge.market_events import EventKind, MarketEvent

if TYPE_CHECKING:
    from financial_brain.forward_edge.session_runner import ForwardSessionRunner

SignalLifecycleState = Literal[
    "RESEARCH_ONLY", "NO_TRADE", "WATCH", "PAPER_ELIGIBLE", "UNFILLED", "OPEN",
    "PARTIALLY_EXITED", "CLOSED", "UNPRICED",
]

_TERMINAL_ORDER_STATES = {"FILLED", "CANCELED", "REJECTED", "MISSED", "EXPIRED"}
_NONPROSPECTIVE_MARKERS = ("fixture", "replay", "synthetic", "backtest")


class IndexSignalLifecycleError(ValueError):
    """An index-signal lifecycle cannot be reconciled from the supplied evidence."""


@dataclass(frozen=True)
class IndexSignalLifecycle:
    forecast_id: str
    forecast_payload_sha256: str
    state: SignalLifecycleState
    reason: str
    evaluated_at_utc: str
    decision_id: str | None
    instrument_id: str | None
    entry_filled_quantity: int
    exit_filled_quantity: int
    remaining_quantity: int
    mark_bid: str | None
    mark_event_id: str | None
    mark_event_sha256: str | None
    evidence_sha256: str
    schema: str = "fb.index-signal-lifecycle.v1"


def _event(raw: dict[str, Any]) -> MarketEvent:
    fields = {key: raw[key] for key in (
        "event_id", "kind", "venue", "instrument_id", "event_time", "received_at",
        "available_at", "payload", "source", "sequence", "decision_time", "evidence_id",
        "source_at", "exchange_at", "published_at", "computed_at",
    ) if key in raw}
    return MarketEvent.from_dict(fields)


def reconcile_index_signal_evidence(*, issue: dict[str, Any], issue_sha256: str,
                                    records: dict[str, Any], evaluated_at: datetime,
                                    exchange_date: str, mode: str) -> IndexSignalLifecycle:
    """Derive one supported status from a verified forecast payload and session records."""
    if evaluated_at.tzinfo is None or evaluated_at.utcoffset() is None:
        raise IndexSignalLifecycleError("lifecycle evaluation time must be timezone-aware")
    if (len(issue_sha256) != 64 or any(char not in "0123456789abcdef" for char in issue_sha256)
            or issue.get("forecast_id") is None):
        raise IndexSignalLifecycleError("forecast lifecycle requires a verified issue identity and hash")
    forecast_id = str(issue["forecast_id"])
    evaluated = evaluated_at.astimezone(timezone.utc)
    snapshot = issue.get("option_quote_snapshot")
    if not isinstance(snapshot, dict):
        raise IndexSignalLifecycleError("verified forecast option snapshot must be an object")
    instrument = snapshot.get("instrument_id")
    decision: dict[str, Any] | None = None
    reason: str
    state: SignalLifecycleState
    entry_filled = exit_filled = remaining = 0
    mark_bid: Decimal | None = None
    mark_event_id: str | None = None
    mark_event_sha: str | None = None

    if (mode != "LIVE_PAPER" or issue.get("session_date") != exchange_date or
            snapshot.get("observation_tier") != "LIVE_OBSERVED" or
            any(marker in str(snapshot.get("source_id", "")).casefold()
                for marker in _NONPROSPECTIVE_MARKERS)):
        state, reason = "RESEARCH_ONLY", "ISSUE_OR_SESSION_IS_NOT_PROSPECTIVE_LIVE_PAPER_EVIDENCE"
    elif issue.get("status") in {"ABSTAINED", "MISSED"}:
        state, reason = "NO_TRADE", f"FORECAST_{issue['status']}"
    elif issue.get("status") != "ISSUED":
        state, reason = "RESEARCH_ONLY", "FORECAST_STATUS_IS_NOT_ISSUED"
    elif issue.get("paper_eligible") is not True:
        state, reason = "WATCH", str(issue.get("paper_eligibility_reason") or "NOT_PAPER_ELIGIBLE")
    else:
        linked = []
        for row in records.get("decisions", []):
            payload = row.get("payload", {})
            if isinstance(payload, dict) and payload.get("forecast_id") == forecast_id:
                linked.append(row)
        matches = [row for row in linked
                   if row["payload"].get("forecast_payload_sha256") == issue_sha256 and
                   row["payload"].get("forecast_model_sha256") == issue.get("model_sha256")]
        if linked and len(matches) != len(linked):
            state, reason = "UNPRICED", "DECISION_FORECAST_HASH_OR_MODEL_BINDING_MISMATCH"
        elif len(matches) > 1:
            state, reason = "UNPRICED", "MULTIPLE_DECISIONS_BIND_THE_SAME_FORECAST"
        elif not matches:
            state, reason = "PAPER_ELIGIBLE", "ISSUED_AND_ELIGIBLE_WITHOUT_A_ROUTED_DECISION"
        else:
            decision = matches[0]
            outcome = decision.get("outcome")
            if outcome in {"NO_TRADE", "WITHHELD", "NO_SIGNAL", "DATA_UNUSABLE"}:
                state, reason = "NO_TRADE", "ROUTER_RECORDED_NONTRADE_DECISION"
            elif outcome != "TRADE":
                state, reason = "UNPRICED", "FORECAST_DECISION_HAS_UNSUPPORTED_OUTCOME"
            else:
                decision_id = str(decision.get("decision_id", ""))
                intents = [row for row in records.get("intents", [])
                           if row.get("decision_id") == decision_id]
                receipts = {row.get("order_id"): row for row in records.get("execution_receipts", [])}
                if len(intents) != 1:
                    if not intents:
                        state, reason = "UNFILLED", "TRADE_DECISION_HAS_NO_OMS_INTENT"
                    else:
                        state, reason = "UNPRICED", "ENTRY_DECISION_HAS_AMBIGUOUS_OMS_INTENTS"
                else:
                    entry_intent = intents[0]
                    entry_receipt = receipts.get(entry_intent.get("order_id"))
                    if (entry_intent.get("instrument_id") != instrument or
                            entry_intent.get("side") != "BUY" or
                            entry_intent.get("quantity_unit") != "OPTION_CONTRACTS"):
                        state, reason = "UNPRICED", "ENTRY_INTENT_DIFFERS_FROM_FORECAST_OPTION_CONTRACT"
                    elif entry_receipt is None:
                        state, reason = "UNFILLED", "ENTRY_ORDER_HAS_NO_RECONCILED_RECEIPT"
                    elif (entry_receipt.get("side") != "BUY" or
                          entry_receipt.get("quantity_unit") != "OPTION_CONTRACTS" or
                          entry_receipt.get("requested_quantity") != entry_intent.get("quantity")):
                        state, reason = "UNPRICED", "ENTRY_RECEIPT_DIFFERS_FROM_CANONICAL_INTENT"
                    else:
                        entry_filled = entry_receipt.get("filled_quantity", 0)
                        if type(entry_filled) is not int or entry_filled < 0:
                            state, reason = "UNPRICED", "ENTRY_RECEIPT_HAS_INVALID_FILL_QUANTITY"
                            entry_filled = 0
                        elif entry_filled == 0:
                            state, reason = "UNFILLED", "ENTRY_ORDER_HAS_ZERO_FILLED_QUANTITY"
                        else:
                            close_decisions = {
                                str(row.get("decision_id")): row for row in records.get("decisions", [])
                                if row.get("outcome") == "CLOSE_POSITION" and
                                isinstance(row.get("payload"), dict) and
                                row["payload"].get("adapter") == "index-option-position-v1" and
                                row["payload"].get("position_id") == decision_id
                            }
                            close_intents = [row for row in records.get("intents", [])
                                             if row.get("decision_id") in close_decisions]
                            oms_states = records.get("accounting", {}).get("oms_order_states", {})
                            unresolved = any(
                                intent.get("order_id") not in receipts or
                                oms_states.get(intent.get("order_id"),
                                               receipts[intent["order_id"]].get("status"))
                                not in _TERMINAL_ORDER_STATES
                                for intent in close_intents
                            )
                            if unresolved:
                                state, reason = "UNPRICED", "EXIT_ORDER_REQUIRES_OMS_RECONCILIATION"
                            else:
                                for intent in close_intents:
                                    receipt = receipts.get(intent.get("order_id"))
                                    if receipt is not None:
                                        fill = receipt.get("filled_quantity", 0)
                                        if (intent.get("instrument_id") != instrument or
                                                intent.get("side") != "SELL" or
                                                intent.get("quantity_unit") != "OPTION_CONTRACTS" or
                                                receipt.get("side") != "SELL" or
                                                receipt.get("quantity_unit") != "OPTION_CONTRACTS" or
                                                receipt.get("requested_quantity") != intent.get("quantity") or
                                                type(fill) is not int or fill < 0):
                                            state, reason = "UNPRICED", "EXIT_RECEIPT_HAS_INVALID_FILL_QUANTITY"
                                            break
                                        exit_filled += fill
                                else:
                                    if exit_filled > entry_filled:
                                        state, reason = "UNPRICED", "EXIT_FILLS_EXCEED_ENTRY_FILLS"
                                    else:
                                        remaining = entry_filled - exit_filled
                                        if remaining == 0:
                                            state, reason = "CLOSED", "ALL_ENTRY_FILLED_QUANTITY_HAS_EXIT_RECEIPTS"
                                        else:
                                            accounting = records.get("accounting", {})
                                            book_quantity = accounting.get("positions", {}).get(instrument)
                                            if type(book_quantity) is not int or book_quantity != remaining:
                                                state, reason = "UNPRICED", "PAPER_INVENTORY_DOES_NOT_RECONCILE_TO_SIGNAL"
                                            else:
                                                quote_rows: list[MarketEvent] = []
                                                for raw in records.get("events", []):
                                                    try:
                                                        observed = _event(raw)
                                                    except (KeyError, TypeError, ValueError):
                                                        continue
                                                    if (observed.instrument_id == instrument and
                                                            observed.kind is EventKind.QUOTE and
                                                            observed.available_at <= evaluated):
                                                        quote_rows.append(observed)
                                                quote_rows.sort(key=lambda item: (item.available_at, item.event_id))
                                                candidate = quote_rows[-1] if quote_rows else None
                                                executable = executable_quote(candidate) if candidate else None
                                                max_age_ms = snapshot.get("max_quote_age_ms", issue.get("max_quote_age_ms"))
                                                if type(max_age_ms) is not int or max_age_ms < 0:
                                                    state, reason = "UNPRICED", "FORECAST_QUOTE_AGE_LIMIT_IS_INVALID"
                                                elif candidate is None or executable is None:
                                                    state, reason = "UNPRICED", "NO_CURRENT_EXECUTABLE_OPTION_QUOTE"
                                                elif any(marker in candidate.source.casefold()
                                                         for marker in _NONPROSPECTIVE_MARKERS):
                                                    state, reason = "UNPRICED", "LATEST_OPTION_QUOTE_IS_NOT_PROSPECTIVE"
                                                else:
                                                    age_ms = (evaluated - candidate.available_at).total_seconds() * 1000
                                                    if age_ms < 0 or age_ms > max_age_ms:
                                                        state, reason = "UNPRICED", "LATEST_OPTION_QUOTE_IS_STALE"
                                                    elif int(executable["bid_quantity"]) < remaining:
                                                        state, reason = "UNPRICED", "BID_DEPTH_CANNOT_EXIT_REMAINING_POSITION"
                                                    else:
                                                        state = "PARTIALLY_EXITED" if exit_filled else "OPEN"
                                                        reason = "FRESH_EXECUTABLE_BID_AND_OMS_INVENTORY_RECONCILE"
                                                        mark_bid = Decimal(str(executable["bid"]))
                                                        mark_event_id = candidate.event_id
                                                        mark_event_sha = candidate.sha256()

    body = {
        "schema": "fb.index-signal-lifecycle.v1", "forecast_id": forecast_id,
        "forecast_payload_sha256": issue_sha256, "state": state, "reason": reason,
        "evaluated_at_utc": evaluated.isoformat(),
        "decision_id": decision.get("decision_id") if decision else None,
        "instrument_id": instrument, "entry_filled_quantity": entry_filled,
        "exit_filled_quantity": exit_filled, "remaining_quantity": remaining,
        "mark_bid": str(mark_bid) if mark_bid is not None else None,
        "mark_event_id": mark_event_id, "mark_event_sha256": mark_event_sha,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode("utf-8")).hexdigest()
    return IndexSignalLifecycle(
        forecast_id=forecast_id, forecast_payload_sha256=issue_sha256, state=state,
        reason=reason, evaluated_at_utc=evaluated.isoformat(),
        decision_id=(str(decision["decision_id"]) if decision else None), instrument_id=instrument,
        entry_filled_quantity=entry_filled, exit_filled_quantity=exit_filled,
        remaining_quantity=remaining, mark_bid=str(mark_bid) if mark_bid is not None else None,
        mark_event_id=mark_event_id,
        mark_event_sha256=mark_event_sha, evidence_sha256=digest,
    )


def reconcile_index_forecast_signal(runner: "ForwardSessionRunner", *,
                                    forecast_journal: sqlite3.Connection,
                                    forecast_id: str, session_id: str,
                                    evaluated_at: datetime) -> IndexSignalLifecycle:
    """Verify the immutable issue and reconcile it against one persisted paper session."""
    try:
        issue, digest = _verified_issue(forecast_journal, forecast_id)
        config = runner.state_store.config(session_id)
        records = runner.records(session_id)
    except (sqlite3.Error, KeyError, TypeError, ValueError, AttributeError) as exc:
        if isinstance(exc, IndexSignalLifecycleError):
            raise
        raise IndexSignalLifecycleError(f"forecast lifecycle evidence is unavailable: {exc}") from exc
    result = reconcile_index_signal_evidence(
        issue=issue, issue_sha256=digest, records=records, evaluated_at=evaluated_at,
        exchange_date=config.exchange_date.isoformat(), mode=getattr(config.mode, "value", config.mode),
    )
    runner.record_index_signal_lifecycle(
        session_id=session_id, occurred_at=evaluated_at, record=asdict(result))
    return result


__all__ = ["IndexSignalLifecycle", "IndexSignalLifecycleError", "SignalLifecycleState",
           "reconcile_index_forecast_signal", "reconcile_index_signal_evidence"]
