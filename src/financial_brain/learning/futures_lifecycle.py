"""Futures learning P&L with variation-margin and stressed-liquidity reconciliation."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping


class FuturesLifecycleError(ValueError):
    """Futures mark, settlement cash, position or margin evidence is inconsistent."""


def _decimal(value: object, field: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise FuturesLifecycleError(f"{field} must be decimal") from exc
    if not result.is_finite():
        raise FuturesLifecycleError(f"{field} must be finite")
    return result


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise FuturesLifecycleError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _sha(value: object, field: str) -> str:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise FuturesLifecycleError(f"{field} must be a lowercase SHA-256")
    return value


@dataclass(frozen=True, slots=True)
class VariationMarginSettlement:
    settlement_id: str
    ledger_event_id: str
    instrument_id: str
    prior_settlement_price: Decimal
    settlement_price: Decimal
    signed_quantity: Decimal
    contract_multiplier: Decimal
    posted_cash_delta: Decimal
    evidence_sha256: str

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip() for value in
               (self.settlement_id, self.ledger_event_id, self.instrument_id)):
            raise FuturesLifecycleError("variation-margin settlement identities are required")
        for name in ("prior_settlement_price", "settlement_price", "signed_quantity",
                     "contract_multiplier", "posted_cash_delta"):
            object.__setattr__(self, name, _decimal(getattr(self, name), name))
        if self.prior_settlement_price <= 0 or self.settlement_price <= 0:
            raise FuturesLifecycleError("settlement prices must be positive")
        if self.signed_quantity == 0 or self.contract_multiplier <= 0:
            raise FuturesLifecycleError("settlement quantity and multiplier must be nonzero/positive")
        expected = ((self.settlement_price - self.prior_settlement_price)
                    * self.signed_quantity * self.contract_multiplier)
        if self.posted_cash_delta != expected:
            raise FuturesLifecycleError("variation-margin cash must equal sourced futures settlement P&L")
        _sha(self.evidence_sha256, "variation-margin source hash")


@dataclass(frozen=True, slots=True)
class FuturesLearningState:
    instrument_id: str
    signed_quantity: Decimal
    variation_margin_cash_inr: Decimal
    unrealized_since_last_settlement_inr: Decimal
    gross_position_pnl_inr: Decimal
    canonical_cash_delta_inr: Decimal
    margin_required_inr: Decimal
    available_collateral_inr: Decimal
    stress_loss_inr: Decimal
    stressed_margin_requirement_inr: Decimal
    margin_gate_passed: bool
    stress_gate_passed: bool
    broker_margin_observed: bool
    ledger_event_sha256: str
    state_sha256: str

    @property
    def learning_eligible(self) -> bool:
        return self.margin_gate_passed and self.stress_gate_passed


def evaluate_futures_learning_state(*, instrument_id: str,
                                    canonical_snapshot: Mapping[str, Any],
                                    canonical_events: tuple[Mapping[str, Any], ...],
                                    settlements: tuple[VariationMarginSettlement, ...],
                                    last_settlement_price: Decimal,
                                    margin_required_inr: Decimal,
                                    available_collateral_inr: Decimal,
                                    stress_price: Decimal,
                                    margin_addon_inr: Decimal = Decimal(0),
                                    as_of: datetime,
                                    max_mark_age: timedelta = timedelta(seconds=90)
                                    ) -> FuturesLearningState:
    """Reconcile VM postings and evaluate margin/stress before learner reward.

    Canonical futures fills do not move notional cash. VM cash is posted from
    ledger events, while open-position unrealized P&L is recomputed only from
    the last settled price to the current mark to avoid counting the same move
    in both cash and mark-to-entry P&L. This result is gross of trading costs
    and does not claim broker margin or liquidation execution was observed.
    """
    if not isinstance(instrument_id, str) or not instrument_id.strip():
        raise FuturesLifecycleError("futures instrument ID is required")
    as_of_utc = _utc(as_of, "futures learning as-of time")
    if not isinstance(max_mark_age, timedelta) or max_mark_age < timedelta(0):
        raise FuturesLifecycleError("maximum futures mark age must be non-negative")
    if not isinstance(canonical_snapshot, Mapping):
        raise FuturesLifecycleError("canonical account snapshot is required")
    if canonical_snapshot.get("projection_complete") is not True or canonical_snapshot.get("unresolved_positions") != []:
        raise FuturesLifecycleError("canonical account projection must be complete and resolved")
    if not isinstance(canonical_events, tuple) or not isinstance(settlements, tuple) or not settlements:
        raise FuturesLifecycleError("canonical events and variation-margin settlements are required")
    positions = canonical_snapshot.get("positions")
    if not isinstance(positions, list):
        raise FuturesLifecycleError("canonical positions are missing")
    futures = [row for row in positions if isinstance(row, Mapping)
               and row.get("asset_class") == "FUTURE" and row.get("instrument_id") == instrument_id]
    if len(futures) != 1:
        raise FuturesLifecycleError("exactly one canonical futures position is required")
    position = futures[0]
    quantity = _decimal(position.get("quantity"), "canonical futures quantity")
    if quantity == 0:
        raise FuturesLifecycleError("open futures quantity is required for this learning state")
    multiplier = _decimal(position.get("multiplier"), "canonical futures multiplier")
    average_cost = _decimal(position.get("average_cost"), "canonical futures entry price")
    if average_cost <= 0:
        raise FuturesLifecycleError("canonical futures entry price must be positive")
    mark = _decimal(position.get("mark"), "canonical futures mark")
    mark_at_raw = position.get("mark_at")
    if not isinstance(mark_at_raw, str):
        raise FuturesLifecycleError("canonical futures mark timestamp is required")
    try:
        mark_at = _utc(datetime.fromisoformat(mark_at_raw.replace("Z", "+00:00")), "futures mark timestamp")
    except ValueError as exc:
        raise FuturesLifecycleError("canonical futures mark timestamp must be ISO-8601") from exc
    if mark_at > as_of_utc or as_of_utc - mark_at > max_mark_age:
        raise FuturesLifecycleError("canonical futures mark is future-dated or stale")
    last_price = _decimal(last_settlement_price, "last settlement price")
    if last_price <= 0:
        raise FuturesLifecycleError("last settlement price must be positive")
    if not settlements:
        raise FuturesLifecycleError("at least one futures variation-margin settlement is required")
    if any(not isinstance(row, VariationMarginSettlement) for row in settlements):
        raise FuturesLifecycleError("variation-margin events must be typed")
    if len({row.settlement_id for row in settlements}) != len(settlements):
        raise FuturesLifecycleError("variation-margin settlement IDs must be unique")
    if len({row.ledger_event_id for row in settlements}) != len(settlements):
        raise FuturesLifecycleError("variation-margin ledger event IDs must be unique")
    if any(row.instrument_id != instrument_id or row.signed_quantity != quantity
           or row.contract_multiplier != multiplier for row in settlements):
        raise FuturesLifecycleError("variation-margin settlement must match the open futures position")
    if settlements[0].prior_settlement_price != average_cost:
        raise FuturesLifecycleError("variation-margin chain must start at the canonical entry basis")
    for previous, current in zip(settlements, settlements[1:]):
        if previous.settlement_price != current.prior_settlement_price:
            raise FuturesLifecycleError("variation-margin price chain is discontinuous")
    if settlements[-1].settlement_price != last_price:
        raise FuturesLifecycleError("last settlement price differs from the sourced VM chain")

    event_by_id = {str(event.get("source_event_id")): event for event in canonical_events}
    for settlement in settlements:
        event = event_by_id.get(settlement.ledger_event_id)
        metadata = event.get("metadata") if isinstance(event, Mapping) else None
        if (event is None or event.get("event_kind") != "CASH_FLOW"
                or not isinstance(metadata, Mapping)
                or metadata.get("cash_flow_type") != "FUTURES_VARIATION_MARGIN"
                or metadata.get("settlement_id") != settlement.settlement_id
                or _decimal(event.get("cash_delta"), "canonical VM cash delta") != settlement.posted_cash_delta
                or _sha(event.get("source_sha256"), "canonical VM event hash") != settlement.evidence_sha256):
            raise FuturesLifecycleError("variation-margin event is not reconciled to canonical cash ledger")
    vm_cash = sum((row.posted_cash_delta for row in settlements), Decimal(0))
    settlement_ids = {row.settlement_id for row in settlements}
    matched_vm_events = []
    for event in canonical_events:
        metadata = event.get("metadata")
        if (event.get("event_kind") == "CASH_FLOW" and isinstance(metadata, Mapping)
                and metadata.get("cash_flow_type") == "FUTURES_VARIATION_MARGIN"
                and metadata.get("settlement_id") in settlement_ids):
            matched_vm_events.append(event)
    expected_vm_event_ids = {row.ledger_event_id for row in settlements}
    if {str(event.get("source_event_id")) for event in matched_vm_events} != expected_vm_event_ids:
        raise FuturesLifecycleError("canonical futures VM event set differs from the settlement chain")
    canonical_cash_delta = sum((_decimal(event.get("cash_delta"), "canonical VM cash delta")
                                for event in matched_vm_events), Decimal(0))
    if canonical_cash_delta != vm_cash:
        raise FuturesLifecycleError("canonical futures VM cash total differs from settlement chain")

    unrealized = (mark - last_price) * quantity * multiplier
    gross_pnl = vm_cash + unrealized
    margin_required = _decimal(margin_required_inr, "margin requirement")
    collateral = _decimal(available_collateral_inr, "available collateral")
    addon = _decimal(margin_addon_inr, "stress margin add-on")
    if min(margin_required, collateral, addon) < 0:
        raise FuturesLifecycleError("margin and collateral amounts must be non-negative")
    stress = _decimal(stress_price, "stress futures price")
    if stress <= 0:
        raise FuturesLifecycleError("stress futures price must be positive")
    stress_move = mark - stress if quantity > 0 else stress - mark
    stress_loss = max(Decimal(0), stress_move * abs(quantity) * multiplier)
    stressed_requirement = margin_required + addon + stress_loss
    margin_pass = collateral >= margin_required
    stress_pass = collateral >= stressed_requirement
    body = {
        "schema": "fb.learning.futures_lifecycle_state.v1",
        "instrument_id": instrument_id, "signed_quantity": str(quantity),
        "contract_multiplier": str(multiplier), "mark": str(mark), "last_settlement_price": str(last_price),
        "variation_margin_cash_inr": str(vm_cash),
        "unrealized_since_last_settlement_inr": str(unrealized),
        "gross_position_pnl_inr": str(gross_pnl),
        "settlement_ids": [row.settlement_id for row in settlements],
        "settlement_evidence_sha256": [row.evidence_sha256 for row in settlements],
        "margin_required_inr": str(margin_required), "available_collateral_inr": str(collateral),
        "stress_price": str(stress), "stress_loss_inr": str(stress_loss),
        "stressed_margin_requirement_inr": str(stressed_requirement),
        "margin_gate_passed": margin_pass, "stress_gate_passed": stress_pass,
        "broker_margin_observed": False,
    }
    ledger_digest = hashlib.sha256(json.dumps([
        {"source_event_id": event.get("source_event_id"), "source_sha256": event.get("source_sha256"),
         "cash_delta": str(event.get("cash_delta")), "metadata": event.get("metadata")}
        for event in matched_vm_events
    ], sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode()).hexdigest()
    return FuturesLearningState(instrument_id, quantity, vm_cash, unrealized, gross_pnl,
                                canonical_cash_delta, margin_required, collateral, stress_loss,
                                stressed_requirement, margin_pass, stress_pass, False,
                                ledger_digest, digest)
