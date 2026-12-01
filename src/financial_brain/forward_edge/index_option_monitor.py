"""Quote-driven protective monitoring for forward paper index-option positions.

Forecast cadence and position-risk cadence are intentionally separate. Call
``monitor_index_option_event`` from the forward runner's protective-exit callback for every
market event; only an observed, fresh, executable quote can produce a priced exit trigger.
This module does not treat an expiry or missing quote as a zero-value fill.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from collections.abc import Callable
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, TYPE_CHECKING
from zoneinfo import ZoneInfo

from financial_brain.forward_edge.market_data import executable_quote
from financial_brain.forward_edge.market_events import EventKind, MarketEvent

if TYPE_CHECKING:
    from financial_brain.forward_edge.session_runner import ForwardSessionRunner

IST = ZoneInfo("Asia/Kolkata")


class IndexOptionMonitorError(ValueError):
    """An option position policy or quote is invalid for protective evaluation."""


@dataclass(frozen=True)
class OptionExitPolicy:
    position_id: str
    instrument_id: str
    underlying_index_id: str
    expiry: date
    quantity: int
    lot_size: int
    quantity_unit: str
    time_exit_at: datetime
    max_quote_age_ms: int
    stop_bid: Decimal | None = None
    target_bid: Decimal | None = None
    schema: str = "fb.index-option-exit-policy.v1"

    def __post_init__(self) -> None:
        if self.schema != "fb.index-option-exit-policy.v1":
            raise IndexOptionMonitorError("unsupported index-option exit-policy schema")
        if not all(value.strip() for value in
                   (self.position_id, self.instrument_id, self.underlying_index_id)):
            raise IndexOptionMonitorError("option exit policy requires position and instrument identities")
        if type(self.quantity) is not int or self.quantity < 1:
            raise IndexOptionMonitorError("option exit quantity must be positive whole contracts")
        if self.quantity_unit != "OPTION_CONTRACTS":
            raise IndexOptionMonitorError("index-option exit quantity unit must be OPTION_CONTRACTS")
        if type(self.lot_size) is not int or self.lot_size < 1 or self.quantity % self.lot_size:
            raise IndexOptionMonitorError("option exit quantity must satisfy its positive frozen lot size")
        if type(self.max_quote_age_ms) is not int or self.max_quote_age_ms < 0:
            raise IndexOptionMonitorError("maximum option quote age must be a nonnegative integer")
        if self.time_exit_at.tzinfo is None or self.time_exit_at.utcoffset() is None:
            raise IndexOptionMonitorError("option time exit must be timezone-aware")
        if self.time_exit_at.astimezone(IST).date() > self.expiry:
            raise IndexOptionMonitorError("option time exit cannot be after contract expiry")
        for label, value in (("stop bid", self.stop_bid), ("target bid", self.target_bid)):
            if value is not None and (not value.is_finite() or value <= 0):
                raise IndexOptionMonitorError(f"option {label} must be positive and finite")
        if self.stop_bid is not None and self.target_bid is not None and self.stop_bid >= self.target_bid:
            raise IndexOptionMonitorError("option stop bid must be below target bid")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "OptionExitPolicy":
        expected = {"schema", "position_id", "instrument_id", "underlying_index_id", "expiry",
                    "quantity", "lot_size", "quantity_unit", "time_exit_at", "max_quote_age_ms",
                    "stop_bid", "target_bid"}
        if set(value) != expected:
            raise IndexOptionMonitorError("option exit policy has missing or unexpected fields")
        try:
            return cls(
                schema=str(value["schema"]), position_id=str(value["position_id"]),
                instrument_id=str(value["instrument_id"]),
                underlying_index_id=str(value["underlying_index_id"]),
                expiry=date.fromisoformat(str(value["expiry"])),
                quantity=value["quantity"], lot_size=value["lot_size"],
                quantity_unit=str(value["quantity_unit"]),
                time_exit_at=datetime.fromisoformat(str(value["time_exit_at"]).replace("Z", "+00:00")),
                max_quote_age_ms=value["max_quote_age_ms"],
                stop_bid=Decimal(str(value["stop_bid"])) if value["stop_bid"] is not None else None,
                target_bid=Decimal(str(value["target_bid"])) if value["target_bid"] is not None else None,
            )
        except (TypeError, ValueError, InvalidOperation) as exc:
            if isinstance(exc, IndexOptionMonitorError):
                raise
            raise IndexOptionMonitorError(f"option exit policy values are invalid: {exc}") from exc

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema, "position_id": self.position_id,
            "instrument_id": self.instrument_id, "underlying_index_id": self.underlying_index_id,
            "expiry": self.expiry.isoformat(), "quantity": self.quantity, "lot_size": self.lot_size,
            "quantity_unit": self.quantity_unit,
            "time_exit_at": self.time_exit_at.astimezone(timezone.utc).isoformat(),
            "max_quote_age_ms": self.max_quote_age_ms,
            "stop_bid": str(self.stop_bid) if self.stop_bid is not None else None,
            "target_bid": str(self.target_bid) if self.target_bid is not None else None,
        }

    @property
    def sha256(self) -> str:
        encoded = json.dumps(self.as_dict(), sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class OptionExitEvaluation:
    position_id: str
    position_quantity: int
    policy_sha256: str
    status: str
    reason: str | None
    event_id: str | None
    evaluated_at: datetime
    bid: Decimal | None
    ask: Decimal | None
    quote_age_ms: int | None
    evidence_sha256: str


@dataclass(frozen=True)
class OptionExitExecution:
    decision_id: str
    receipt: dict[str, Any] | None


def evaluate_option_exit(policy: OptionExitPolicy, event: MarketEvent | None, *,
                         evaluated_at: datetime, invalidation_reason: str | None = None,
                         invalidation_evidence_sha256: str | None = None,
                         position_quantity: int | None = None) -> OptionExitEvaluation:
    """Evaluate a long option against its frozen stop/target/time/expiry policy.

    ``UNPRICED`` is an evidence state, not a fill. Missing, stale, wrong-contract, replay-labelled,
    or post-expiry quotes never produce a synthetic zero-price or last-mark close.
    """
    if evaluated_at.tzinfo is None or evaluated_at.utcoffset() is None:
        raise IndexOptionMonitorError("option evaluation clock must be timezone-aware")
    at = evaluated_at.astimezone(timezone.utc)
    quantity = policy.quantity if position_quantity is None else position_quantity
    if type(quantity) is not int or not 0 < quantity <= policy.quantity:
        raise IndexOptionMonitorError("remaining option position must be positive whole contracts within frozen size")
    quote_age_ms: int | None = None
    bid = ask = None
    status, reason = "HOLD", None
    if invalidation_reason is not None:
        if not invalidation_reason.strip() or not isinstance(invalidation_evidence_sha256, str) or \
                len(invalidation_evidence_sha256) != 64 or any(
                    char not in "0123456789abcdef" for char in invalidation_evidence_sha256):
            raise IndexOptionMonitorError("option invalidation requires a reason and evidence SHA-256")
        status, reason = "EXIT", "INVALIDATION"
    if event is None:
        status, reason = "UNPRICED", "MISSING_OPTION_QUOTE"
    elif event.kind is not EventKind.QUOTE or event.instrument_id != policy.instrument_id:
        status, reason = "IGNORED", "UNRELATED_MARKET_EVENT"
    elif any(marker in event.source.casefold() for marker in ("fixture", "replay", "synthetic", "backtest")):
        status, reason = "UNPRICED", "NON_PROSPECTIVE_QUOTE_SOURCE"
    elif event.available_at > at:
        status, reason = "UNPRICED", "QUOTE_NOT_YET_AVAILABLE"
    elif event.available_at.astimezone(IST).date() > policy.expiry:
        status, reason = "UNPRICED", "QUOTE_AFTER_OPTION_EXPIRY"
    else:
        quote_age_ms = int((at - event.available_at.astimezone(timezone.utc)).total_seconds() * 1000)
        executable = executable_quote(event)
        if quote_age_ms < 0 or quote_age_ms > policy.max_quote_age_ms or executable is None:
            status, reason = "UNPRICED", "STALE_OR_NONEXECUTABLE_OPTION_QUOTE"
        else:
            bid, ask = Decimal(str(executable["bid"])), Decimal(str(executable["ask"]))
            if status != "EXIT":
                if at.astimezone(IST).date() > policy.expiry:
                    status, reason = "UNPRICED", "EXPIRED_WITHOUT_SETTLEMENT_EVIDENCE"
                elif policy.stop_bid is not None and bid <= policy.stop_bid:
                    status, reason = "EXIT", "STOP"
                elif policy.target_bid is not None and bid >= policy.target_bid:
                    status, reason = "EXIT", "TAKE_PROFIT"
                elif at.astimezone(IST).date() == policy.expiry:
                    status, reason = "EXIT", "EXPIRY"
                elif at >= policy.time_exit_at.astimezone(timezone.utc):
                    status, reason = "EXIT", "TIME"
    evidence = {
        "schema": "fb.index-option-monitor-evaluation.v1", "position_id": policy.position_id,
        "position_quantity": quantity, "policy_sha256": policy.sha256, "status": status, "reason": reason,
        "event_id": event.event_id if event else None,
        "event_sha256": event.sha256() if event else None,
        "instrument_id": event.instrument_id if event else policy.instrument_id,
        "evaluated_at": at.isoformat(), "bid": str(bid) if bid is not None else None,
        "ask": str(ask) if ask is not None else None, "quote_age_ms": quote_age_ms,
        "invalidation_evidence_sha256": invalidation_evidence_sha256,
    }
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode("utf-8")).hexdigest()
    return OptionExitEvaluation(policy.position_id, quantity, policy.sha256, status, reason,
                                event.event_id if event else None, at, bid, ask, quote_age_ms, digest)


def monitor_index_option_event(runner: "ForwardSessionRunner", *, session_id: str,
                               policy: OptionExitPolicy, event: MarketEvent | None,
                               evaluated_at: datetime, invalidation_reason: str | None = None,
                               invalidation_evidence_sha256: str | None = None) -> OptionExitEvaluation:
    """Verify the frozen opening policy, verify the journaled quote, and persist one monitor result."""
    records = runner.records(session_id)
    decisions = [row for row in records["decisions"]
                 if row.get("decision_id") == policy.position_id and row.get("outcome") == "TRADE"]
    if len(decisions) != 1:
        raise IndexOptionMonitorError("option position policy must bind exactly one opening decision")
    opening_payload = decisions[0].get("payload", {})
    stored_policy = opening_payload.get("option_exit_policy") if isinstance(opening_payload, dict) else None
    stored_hash = opening_payload.get("option_exit_policy_sha256") if isinstance(opening_payload, dict) else None
    if stored_policy != policy.as_dict() or stored_hash != policy.sha256:
        raise IndexOptionMonitorError("option exit policy differs from the immutable opening decision")
    candidate = opening_payload.get("candidate_intent")
    if not isinstance(candidate, dict) or candidate.get("symbol") != policy.instrument_id:
        raise IndexOptionMonitorError("option position has no matching canonical opening intent")
    entry_receipts = [row for row in records["execution_receipts"]
                      if row.get("order_id") == candidate.get("intent_id")]
    if len(entry_receipts) != 1:
        raise IndexOptionMonitorError("option position requires one persisted opening execution receipt")
    entry_receipt = entry_receipts[0]
    entry_filled = entry_receipt.get("filled_quantity")
    if (entry_receipt.get("side") != "BUY" or entry_receipt.get("quantity_unit") != "OPTION_CONTRACTS" or
            type(entry_filled) is not int or entry_filled < 1 or entry_filled > policy.quantity):
        raise IndexOptionMonitorError("option opening receipt does not establish a filled long position")
    close_decisions = {row["decision_id"] for row in records["decisions"]
                       if row.get("outcome") == "CLOSE_POSITION" and
                       isinstance(row.get("payload"), dict) and
                       row["payload"].get("adapter") == "index-option-position-v1" and
                       row["payload"].get("position_id") == policy.position_id}
    close_order_ids = {row["order_id"] for row in records["intents"]
                       if row.get("decision_id") in close_decisions}
    exits = [row for row in records["execution_receipts"]
             if row.get("side") == "SELL" and row.get("order_id") in close_order_ids]
    exited = sum(row.get("filled_quantity", 0) for row in exits)
    remaining = entry_filled - exited
    if remaining <= 0:
        at = evaluated_at.astimezone(timezone.utc)
        encoded = json.dumps({"position_id": policy.position_id, "policy_sha256": policy.sha256,
                              "status": "CLOSED", "evaluated_at": at.isoformat()},
                             sort_keys=True, separators=(",", ":"), allow_nan=False)
        evaluation = OptionExitEvaluation(policy.position_id, 0, policy.sha256, "CLOSED", None,
                                          event.event_id if event else None, at, None, None, None,
                                          hashlib.sha256(encoded.encode("utf-8")).hexdigest())
        runner.record_position_monitor_sample(
            session_id=session_id, monitor_id=evaluation.evidence_sha256,
            occurred_at=evaluation.evaluated_at,
            record=asdict(evaluation) | {"session_id": session_id, "instrument_id": policy.instrument_id})
        return evaluation
    if records["accounting"].get("positions", {}).get(policy.instrument_id, 0) < remaining:
        raise IndexOptionMonitorError("paper accounting inventory is below the option monitor's remaining quantity")
    if event is not None:
        try:
            journaled, _ = runner.source_event(session_id, event.event_id)
        except ValueError as exc:
            raise IndexOptionMonitorError("option monitoring quote is absent from the runner journal") from exc
        if journaled != event:
            raise IndexOptionMonitorError("option monitoring quote differs from the runner journal")
    evaluation = evaluate_option_exit(policy, event, evaluated_at=evaluated_at,
                                      invalidation_reason=invalidation_reason,
                                      invalidation_evidence_sha256=invalidation_evidence_sha256,
                                      position_quantity=remaining)
    if evaluation.status == "IGNORED":
        return evaluation
    exposure_key = f"index-option:{policy.position_id}"
    if evaluation.status == "UNPRICED":
        exposure_type = ("STALE_MARK" if evaluation.reason == "STALE_OR_NONEXECUTABLE_OPTION_QUOTE"
                         else "NO_CONFIRMABLE_QUOTE")
        runner.record_unresolved_exposure(
            session_id=session_id, exposure_type=exposure_type, exposure_key=exposure_key,
            reason=evaluation.reason or "open index option is unpriced",
            occurred_at=evaluation.evaluated_at, instrument_id=policy.instrument_id,
            order_id=policy.position_id, quantity=evaluation.position_quantity,
        )
    else:
        active_exposures = [row for row in records.get("unresolved_exposures", [])
                            if row.get("exposure_key") == exposure_key]
        for exposure in active_exposures:
            runner.resolve_unresolved_exposure(
                session_id=session_id, exposure_id=exposure["exposure_id"],
                evidence_event_id=event.event_id if event else "", resolution="FRESH_MARK",
                reason="A fresh executable quote restored an option mark.",
                resolved_at=evaluation.evaluated_at,
            )
    record = asdict(evaluation) | {
        "session_id": session_id, "event_sha256": event.sha256() if event else None,
        "instrument_id": policy.instrument_id,
        # Day-end risk reconciliation consumes this frozen stop when present. Missing
        # stops remain explicit open-risk gaps instead of being inferred from a mark.
        "stop_price": policy.stop_bid,
    }
    runner.record_position_monitor_sample(
        session_id=session_id, monitor_id=evaluation.evidence_sha256,
        occurred_at=evaluation.evaluated_at, record=record)
    runner.record_component_heartbeat(
        session_id=session_id, component="position_monitor",
        heartbeat_id=f"index-option-monitor:{policy.position_id}:{evaluation.evidence_sha256}",
        occurred_at=evaluation.evaluated_at,
        last_good_event_id=event.event_id if event and evaluation.status != "UNPRICED" else None,
        last_good_event_at=event.available_at if event and evaluation.status != "UNPRICED" else None)
    return evaluation


def open_index_option_policies(runner: "ForwardSessionRunner", *, session_id: str
                               ) -> tuple[OptionExitPolicy, ...]:
    """Rebuild open index-option policies from frozen decisions, fills and close receipts."""
    records = runner.records(session_id)
    receipts = {row["order_id"]: row for row in records["execution_receipts"]}
    oms_states = records.get("accounting", {}).get("oms_order_states", {})
    intents_by_decision: dict[str, list[dict[str, Any]]] = {}
    for intent in records["intents"]:
        intents_by_decision.setdefault(intent["decision_id"], []).append(intent)
    closes_by_position: dict[str, set[str]] = {}
    for decision in records["decisions"]:
        payload = decision.get("payload")
        if (decision.get("outcome") == "CLOSE_POSITION" and isinstance(payload, dict) and
                payload.get("adapter") == "index-option-position-v1"):
            closes_by_position.setdefault(str(payload.get("position_id")), set()).add(
                decision["decision_id"])
    policies: list[OptionExitPolicy] = []
    for decision in records["decisions"]:
        payload = decision.get("payload")
        raw_policy = payload.get("option_exit_policy") if isinstance(payload, dict) else None
        policy_hash = payload.get("option_exit_policy_sha256") if isinstance(payload, dict) else None
        if decision.get("outcome") != "TRADE" or raw_policy is None:
            continue
        try:
            policy = OptionExitPolicy.from_dict(raw_policy)
        except (IndexOptionMonitorError, TypeError) as exc:
            raise IndexOptionMonitorError("opening decision contains a corrupt option exit policy") from exc
        if policy.position_id != decision["decision_id"] or policy.sha256 != policy_hash:
            raise IndexOptionMonitorError("opening decision option exit policy hash or identity is invalid")
        intents = intents_by_decision.get(decision["decision_id"], [])
        if len(intents) != 1:
            continue
        entry = receipts.get(intents[0]["order_id"])
        if entry is None or entry.get("side") != "BUY" or entry.get("quantity_unit") != "OPTION_CONTRACTS":
            continue
        entry_filled = entry.get("filled_quantity")
        if type(entry_filled) is not int or entry_filled <= 0:
            continue
        closed_decisions = closes_by_position.get(policy.position_id, set())
        closed_orders = {row["order_id"] for name in closed_decisions
                         for row in intents_by_decision.get(name, [])}
        # An unreceipted or nonterminal close intent is an OMS ambiguity. Do not create a
        # second exit order while reconciliation is pending; resume monitoring after its
        # terminal receipt establishes the remaining quantity.
        if any(order not in receipts or
               oms_states.get(order, receipts[order].get("status")) not in
               {"FILLED", "CANCELED", "REJECTED", "MISSED", "EXPIRED"}
               for order in closed_orders):
            continue
        exited = sum(int(receipts[order]["filled_quantity"]) for order in closed_orders
                     if order in receipts)
        if exited > entry_filled:
            raise IndexOptionMonitorError("option exit fills exceed the opening filled quantity")
        if entry_filled > exited:
            policies.append(policy)
    return tuple(sorted(policies, key=lambda item: (item.instrument_id, item.position_id)))


def monitor_open_index_option_event(runner: "ForwardSessionRunner", *, session_id: str,
                                    event: MarketEvent, evaluated_at: datetime,
                                    invalidations: Mapping[str, tuple[str, str]] | None = None
                                    ) -> tuple[OptionExitEvaluation, ...]:
    """Ready-to-wire callback body for ``run_event_loop`` protective-exit evaluation."""
    invalidations = invalidations or {}
    evaluations = []
    for policy in open_index_option_policies(runner, session_id=session_id):
        invalidation = invalidations.get(policy.position_id)
        reason, digest = invalidation if invalidation is not None else (None, None)
        result = monitor_index_option_event(
            runner, session_id=session_id, policy=policy, event=event,
            evaluated_at=evaluated_at, invalidation_reason=reason,
            invalidation_evidence_sha256=digest,
        )
        if result.status != "IGNORED":
            evaluations.append(result)
    return tuple(evaluations)


def index_option_protective_exit_handler(*, session_id: str,
                                         invalidations: Mapping[str, tuple[str, str]] | None = None
                                         ) -> Callable[[MarketEvent, "ForwardSessionRunner"], None]:
    """Build the runner's ``evaluate_protective_exits`` callback for an index-option session.

    Pass the returned callback to ``ForwardSessionRunner.run_event_loop``. It observes each
    event at its availability time, separate from the completed-bar forecast callback.
    """
    frozen_invalidations = dict(invalidations or {})

    def evaluate(event: MarketEvent, runner: "ForwardSessionRunner") -> None:
        monitor_open_index_option_event(
            runner, session_id=session_id, event=event, evaluated_at=event.available_at,
            invalidations=frozen_invalidations,
        )

    return evaluate


def execute_index_option_exit(runner: "ForwardSessionRunner", *, session_id: str,
                              policy: OptionExitPolicy, evaluation: OptionExitEvaluation,
                              manifest: dict[str, Any], risk: dict[str, Any],
                              execution: dict[str, Any]) -> OptionExitExecution:
    """Persist a triggered close decision and risk verdict, then submit a paper SELL intent.

    The quote used to trigger the exit is also the only permissible execution quote in this
    call. The runner still applies order latency, price-band, costs, liquidity, position, OMS,
    and ledger checks. A denied risk verdict remains journaled and creates no order.
    """
    if (evaluation.status != "EXIT" or evaluation.reason not in
            {"STOP", "TAKE_PROFIT", "TIME", "EXPIRY", "INVALIDATION"} or
            evaluation.policy_sha256 != policy.sha256 or not evaluation.event_id or
            evaluation.position_quantity < 1):
        raise IndexOptionMonitorError("option exit execution requires a matching priced exit trigger")
    allowed = risk.get("allowed")
    if type(allowed) is not bool or not str(risk.get("policy_id", "")).strip():
        raise IndexOptionMonitorError("option exit requires an explicit risk verdict and policy identity")
    if manifest.get("decision_id") == "" or manifest.get("decision_id") is None:
        raise IndexOptionMonitorError("option exit requires a canonical decision manifest")
    records = runner.records(session_id)
    if int(records["accounting"]["positions"].get(policy.instrument_id, 0)) < evaluation.position_quantity:
        raise IndexOptionMonitorError("paper inventory is below the frozen option exit quantity")
    event, _ = runner.source_event(session_id, evaluation.event_id)
    try:
        execution_price = Decimal(str(execution.get("limit_price")))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise IndexOptionMonitorError("option exit limit price is invalid") from exc
    if (event.kind is not EventKind.QUOTE or event.instrument_id != policy.instrument_id or
            evaluation.bid is None or execution.get("event_id") != evaluation.event_id or
            execution_price != evaluation.bid):
        raise IndexOptionMonitorError("option exit must execute at its triggering instrument's observed bid quote")
    session_id_key = f"index-option-exit:{policy.position_id}:{session_id}:{evaluation.event_id}"
    if manifest.get("decision_id") != session_id_key:
        raise IndexOptionMonitorError("option exit manifest decision ID differs from its stable event identity")
    exit_policy_sha = policy.sha256
    payload = {
        "adapter": "index-option-position-v1", "position_id": policy.position_id,
        "signal_id": policy.position_id, "instrument_id": policy.instrument_id,
        "position_quantity": evaluation.position_quantity, "quantity_unit": "OPTION_CONTRACTS",
        "lot_size": policy.lot_size, "side": "SELL", "exit_reason": evaluation.reason,
        "trigger_event_id": evaluation.event_id, "exit_policy_sha256": exit_policy_sha,
        "exit_evaluation_sha256": evaluation.evidence_sha256, "exit_bid": str(evaluation.bid),
    }
    reason_code = f"OPTION_POSITION_EXIT_{evaluation.reason}"
    runner.decide(
        session_id=session_id, strategy_id="index-option-position-monitor",
        decision_id=session_id_key, outcome="CLOSE_POSITION", input_event_ids=(evaluation.event_id,),
        decided_at=evaluation.evaluated_at, reason_codes=(reason_code,), payload=payload,
    )
    runner.record_decision_manifest(session_id=session_id, decision_id=session_id_key, manifest=manifest)
    runner.record_risk_verdict(
        session_id=session_id, decision_id=session_id_key,
        verdict_id=str(risk.get("verdict_id", f"{session_id_key}:risk")),
        allowed=allowed, policy_id=str(risk.get("policy_id", "")),
        policy_sha256=str(risk.get("policy_sha256", "")),
        reason_codes=tuple(str(value) for value in risk.get("reason_codes", ())),
        assessed_at=risk.get("assessed_at", evaluation.evaluated_at),
        risk_model_evidence=risk.get("risk_model_evidence"),
    )
    latest_risk = next(row for row in runner.records(session_id)["risk_verdicts"]
                       if row["decision_id"] == session_id_key)
    if latest_risk.get("allowed") is not True:
        return OptionExitExecution(session_id_key, None)
    order_id = f"{session_id_key}:sell"
    protected = {"order_id", "decision_id", "side", "quantity", "quantity_unit"}
    if protected & execution.keys():
        raise IndexOptionMonitorError("option exit execution controls cannot override frozen close identity")
    execution_controls = {key: value for key, value in execution.items() if key != "event_id"}
    receipt = runner.execute_paper_intent(
        session_id=session_id, order_id=order_id, decision_id=session_id_key,
        side="SELL", quantity=evaluation.position_quantity, quantity_unit="OPTION_CONTRACTS",
        event_id=evaluation.event_id, **execution_controls,
    )
    return OptionExitExecution(session_id_key, receipt)


__all__ = ["IndexOptionMonitorError", "OptionExitEvaluation", "OptionExitExecution", "OptionExitPolicy",
           "evaluate_option_exit", "execute_index_option_exit", "index_option_protective_exit_handler",
           "monitor_index_option_event", "monitor_open_index_option_event", "open_index_option_policies"]
