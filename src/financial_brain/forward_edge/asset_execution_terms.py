"""Unified per-asset execution constraints with explicit evidence and cost floors."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from enum import StrEnum

from financial_brain.portfolio.canonical_ledger import AssetClass


class AssetExecutionTermsError(ValueError):
    """Execution terms are missing, stale, unsupported or violated."""


class LiquidityBasis(StrEnum):
    TRADED_UNITS = "TRADED_UNITS"
    CONTRACT_UNITS = "CONTRACT_UNITS"
    SUBSCRIPTION_CAPACITY = "SUBSCRIPTION_CAPACITY"


def _decimal(value: Decimal | str | int, name: str) -> Decimal:
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise AssetExecutionTermsError(f"{name} must be decimal") from exc
    if not parsed.is_finite():
        raise AssetExecutionTermsError(f"{name} must be finite")
    return parsed


def _sha(value: str, field: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)):
        raise AssetExecutionTermsError(f"{field} must be lowercase SHA-256")


def _aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise AssetExecutionTermsError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class AssetExecutionTerms:
    """Effective-dated quantity, liquidity, minimum-cost and delay model for one asset."""

    instrument_id: str
    asset_class: AssetClass
    liquidity_basis: LiquidityBasis
    effective_from: date
    effective_to: date | None
    quantity_increment: Decimal
    minimum_notional_inr: Decimal
    maximum_participation_fraction: Decimal
    minimum_order_cost_inr: Decimal
    minimum_cost_per_quantity_unit_inr: Decimal
    modeled_execution_delay: timedelta
    source_ref: str
    source_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, str) or not self.instrument_id.strip():
            raise AssetExecutionTermsError("instrument ID is required")
        if not isinstance(self.asset_class, AssetClass):
            raise AssetExecutionTermsError("asset class must use the canonical AssetClass enum")
        if not isinstance(self.liquidity_basis, LiquidityBasis):
            raise AssetExecutionTermsError("liquidity basis must use the closed LiquidityBasis enum")
        expected_basis = (LiquidityBasis.CONTRACT_UNITS if self.asset_class in
                          {AssetClass.OPTION, AssetClass.FUTURE} else
                          LiquidityBasis.SUBSCRIPTION_CAPACITY if self.asset_class is AssetClass.MUTUAL_FUND else
                          LiquidityBasis.TRADED_UNITS)
        if self.liquidity_basis is not expected_basis:
            raise AssetExecutionTermsError("liquidity basis does not match the instrument asset class")
        if not isinstance(self.effective_from, date) or (
                self.effective_to is not None and self.effective_to < self.effective_from):
            raise AssetExecutionTermsError("effective date range is invalid")
        for name in ("quantity_increment", "minimum_notional_inr", "maximum_participation_fraction",
                     "minimum_order_cost_inr", "minimum_cost_per_quantity_unit_inr"):
            value = _decimal(getattr(self, name), name)
            if value < 0 or (name in {"quantity_increment", "maximum_participation_fraction"} and value == 0):
                raise AssetExecutionTermsError(f"{name} must be positive" if name in
                    {"quantity_increment", "maximum_participation_fraction"} else f"{name} cannot be negative")
            object.__setattr__(self, name, value)
        if self.maximum_participation_fraction > 1:
            raise AssetExecutionTermsError("maximum participation must be at most one")
        if not isinstance(self.modeled_execution_delay, timedelta) or self.modeled_execution_delay < timedelta(0):
            raise AssetExecutionTermsError("modeled execution delay must be non-negative")
        if not isinstance(self.source_ref, str) or not self.source_ref.strip():
            raise AssetExecutionTermsError("source reference is required")
        _sha(self.source_sha256, "source hash")

    def digest(self) -> str:
        body = {
            "instrument_id": self.instrument_id,
            "asset_class": self.asset_class.value,
            "liquidity_basis": self.liquidity_basis.value,
            "effective_from": self.effective_from.isoformat(),
            "effective_to": self.effective_to.isoformat() if self.effective_to else None,
            "quantity_increment": str(self.quantity_increment),
            "minimum_notional_inr": str(self.minimum_notional_inr),
            "maximum_participation_fraction": str(self.maximum_participation_fraction),
            "minimum_order_cost_inr": str(self.minimum_order_cost_inr),
            "minimum_cost_per_quantity_unit_inr": str(self.minimum_cost_per_quantity_unit_inr),
            "modeled_execution_delay_seconds": self.modeled_execution_delay.total_seconds(),
            "source_ref": self.source_ref,
            "source_sha256": self.source_sha256,
        }
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                        allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ExecutionIntentEconomics:
    intent_id: str
    instrument_id: str
    asset_class: AssetClass
    liquidity_basis: LiquidityBasis
    decision_at: datetime
    requested_quantity: Decimal
    reference_price_inr: Decimal
    observed_volume_quantity: Decimal
    liquidity_evidence_sha256: str
    modeled_cost_inr: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.intent_id, str) or not self.intent_id.strip():
            raise AssetExecutionTermsError("intent ID is required")
        if not isinstance(self.instrument_id, str) or not self.instrument_id.strip():
            raise AssetExecutionTermsError("intent instrument ID is required")
        if not isinstance(self.asset_class, AssetClass):
            raise AssetExecutionTermsError("intent asset class must use the canonical AssetClass enum")
        if not isinstance(self.liquidity_basis, LiquidityBasis):
            raise AssetExecutionTermsError("intent liquidity basis must use the closed LiquidityBasis enum")
        object.__setattr__(self, "decision_at", _aware(self.decision_at, "decision time"))
        _sha(self.liquidity_evidence_sha256, "liquidity evidence hash")
        for name in ("requested_quantity", "reference_price_inr", "observed_volume_quantity", "modeled_cost_inr"):
            value = _decimal(getattr(self, name), name)
            if value < 0 or (name != "modeled_cost_inr" and value == 0):
                raise AssetExecutionTermsError(f"{name} must be positive" if name != "modeled_cost_inr"
                                               else "modeled cost cannot be negative")
            object.__setattr__(self, name, value)


@dataclass(frozen=True, slots=True)
class ExecutionEconomicsReceipt:
    intent_id: str
    instrument_id: str
    asset_class: AssetClass
    intended_notional_inr: Decimal
    participation_fraction: Decimal
    modeled_cost_inr: Decimal
    minimum_cost_floor_inr: Decimal
    conservative_cost_inr: Decimal
    modeled_execution_delay_seconds: float
    terms_sha256: str
    receipt_sha256: str


def assess_execution_economics(*, intent: ExecutionIntentEconomics,
                               terms: AssetExecutionTerms,
                               trade_date: date) -> ExecutionEconomicsReceipt:
    """Validate size/participation and preserve cost floor and delay as distinct fields.

    ``modeled_cost_inr`` is supplied by the asset-specific statutory/broker cost adapter.
    This function applies only the independently configured minimum-cost floor and never
    substitutes the floor for posted accounting charges.
    """
    if not isinstance(intent, ExecutionIntentEconomics) or not isinstance(terms, AssetExecutionTerms):
        raise AssetExecutionTermsError("typed execution intent and asset terms are required")
    if intent.instrument_id != terms.instrument_id or intent.asset_class is not terms.asset_class:
        raise AssetExecutionTermsError("execution intent does not match effective instrument terms")
    if intent.liquidity_basis is not terms.liquidity_basis:
        raise AssetExecutionTermsError("liquidity evidence basis differs from effective instrument terms")
    if not isinstance(trade_date, date) or trade_date < terms.effective_from or (
            terms.effective_to is not None and trade_date > terms.effective_to):
        raise AssetExecutionTermsError("asset execution terms are not effective on trade date")
    if intent.requested_quantity % terms.quantity_increment != 0:
        raise AssetExecutionTermsError("requested quantity does not match asset lot/precision increment")
    notional = intent.requested_quantity * intent.reference_price_inr
    if notional < terms.minimum_notional_inr:
        raise AssetExecutionTermsError("intended order notional is below the asset minimum")
    participation = intent.requested_quantity / intent.observed_volume_quantity
    if participation > terms.maximum_participation_fraction:
        raise AssetExecutionTermsError("order exceeds the asset maximum participation fraction")
    unit_floor = intent.requested_quantity * terms.minimum_cost_per_quantity_unit_inr
    minimum_floor = max(terms.minimum_order_cost_inr, unit_floor)
    conservative = max(intent.modeled_cost_inr, minimum_floor)
    body = {
        "schema": "fb.forward_edge.execution_economics.v1",
        "intent_id": intent.intent_id,
        "instrument_id": intent.instrument_id,
        "asset_class": intent.asset_class.value,
        "liquidity_basis": intent.liquidity_basis.value,
        "trade_date": trade_date.isoformat(),
        "decision_at_utc": intent.decision_at.isoformat(),
        "requested_quantity": str(intent.requested_quantity),
        "reference_price_inr": str(intent.reference_price_inr),
        "intended_notional_inr": str(notional),
        "observed_volume_quantity": str(intent.observed_volume_quantity),
        "liquidity_evidence_sha256": intent.liquidity_evidence_sha256,
        "participation_fraction": str(participation),
        "modeled_cost_inr": str(intent.modeled_cost_inr),
        "minimum_cost_floor_inr": str(minimum_floor),
        "conservative_cost_inr": str(conservative),
        "modeled_execution_delay_seconds": terms.modeled_execution_delay.total_seconds(),
        "terms_sha256": terms.digest(),
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode()).hexdigest()
    return ExecutionEconomicsReceipt(
        intent.intent_id, intent.instrument_id, intent.asset_class, notional, participation,
        intent.modeled_cost_inr, minimum_floor, conservative,
        terms.modeled_execution_delay.total_seconds(), terms.digest(), digest)


__all__ = ["AssetExecutionTerms", "AssetExecutionTermsError", "ExecutionEconomicsReceipt",
           "ExecutionIntentEconomics", "LiquidityBasis", "assess_execution_economics"]
