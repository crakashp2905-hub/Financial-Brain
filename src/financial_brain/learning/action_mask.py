"""Fail-closed RL action masks for tradability, time, loss, concentration and order type."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from typing import Mapping


class ActionMaskError(ValueError):
    """Malformed market/account constraints for an RL action mask."""


def _decimal(value: Decimal | str | int | float, field: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ActionMaskError(f"{field} must be decimal") from exc
    if not result.is_finite():
        raise ActionMaskError(f"{field} must be finite")
    return result


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ActionMaskError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class ActionCandidate:
    action_id: str
    instrument_id: str | None
    order_type: str | None
    incremental_max_loss_inr: Decimal
    resulting_concentration_fraction: Decimal
    required_remaining_seconds: int = 0
    requires_contract_expiry: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.action_id, str) or not self.action_id.strip():
            raise ActionMaskError("action ID is required")
        for field in ("instrument_id", "order_type"):
            value = getattr(self, field)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ActionMaskError(f"{field} must be nonempty or absent")
        loss = _decimal(self.incremental_max_loss_inr, "incremental max loss")
        concentration = _decimal(self.resulting_concentration_fraction, "resulting concentration")
        if loss < 0 or not 0 <= concentration <= 1:
            raise ActionMaskError("candidate loss and concentration must be non-negative/in range")
        if type(self.required_remaining_seconds) is not int or self.required_remaining_seconds < 0:
            raise ActionMaskError("required remaining seconds must be non-negative")
        if type(self.requires_contract_expiry) is not bool:
            raise ActionMaskError("contract-expiry requirement must be boolean")
        if self.action_id == "CASH":
            if any(value is not None for value in (self.instrument_id, self.order_type)) or loss != 0:
                raise ActionMaskError("CASH fallback cannot carry instrument, order, or incremental loss")
        elif self.instrument_id is None or self.order_type is None:
            raise ActionMaskError("trading action needs an instrument and permitted order type")
        object.__setattr__(self, "incremental_max_loss_inr", loss)
        object.__setattr__(self, "resulting_concentration_fraction", concentration)


@dataclass(frozen=True, slots=True)
class ActionMaskContext:
    now: datetime
    session_close: datetime
    contract_expiries: Mapping[str, datetime]
    tradable_instruments: frozenset[str]
    permitted_order_types: frozenset[str]
    remaining_max_loss_inr: Decimal
    max_concentration_fraction: Decimal
    context_sha256: str

    def __post_init__(self) -> None:
        now, close = _utc(self.now, "now"), _utc(self.session_close, "session_close")
        if close <= now:
            raise ActionMaskError("session close must follow decision time")
        expiries = {name: _utc(value, "contract expiry")
                    for name, value in self.contract_expiries.items()}
        if any(not isinstance(name, str) or not name.strip() for name in expiries):
            raise ActionMaskError("contract expiry map needs instrument IDs")
        if not isinstance(self.tradable_instruments, frozenset) or any(
            not isinstance(value, str) or not value.strip() for value in self.tradable_instruments
        ):
            raise ActionMaskError("explicit tradable-instrument set is required")
        if not isinstance(self.permitted_order_types, frozenset) or any(
            not isinstance(value, str) or not value.strip() for value in self.permitted_order_types
        ):
            raise ActionMaskError("explicit permitted order-type set is required")
        loss = _decimal(self.remaining_max_loss_inr, "remaining max loss")
        concentration = _decimal(self.max_concentration_fraction, "maximum concentration")
        if loss < 0 or not 0 <= concentration <= 1:
            raise ActionMaskError("remaining loss and concentration bounds are invalid")
        if (not isinstance(self.context_sha256, str) or len(self.context_sha256) != 64
                or any(ch not in "0123456789abcdef" for ch in self.context_sha256)):
            raise ActionMaskError("decision context SHA-256 is required")
        object.__setattr__(self, "now", now)
        object.__setattr__(self, "session_close", close)
        object.__setattr__(self, "contract_expiries", MappingProxyType(expiries))
        object.__setattr__(self, "remaining_max_loss_inr", loss)
        object.__setattr__(self, "max_concentration_fraction", concentration)


@dataclass(frozen=True, slots=True)
class ActionMaskReport:
    eligible_actions: tuple[str, ...]
    masked_reasons: Mapping[str, tuple[str, ...]]
    context_sha256: str
    mask_sha256: str
    fallback_only: bool


def build_action_mask(candidates: tuple[ActionCandidate, ...], *,
                      context: ActionMaskContext) -> ActionMaskReport:
    if not isinstance(candidates, tuple) or not candidates or any(
        not isinstance(row, ActionCandidate) for row in candidates
    ):
        raise ActionMaskError("typed action candidates are required")
    ids = tuple(row.action_id for row in candidates)
    if len(set(ids)) != len(ids) or "CASH" not in ids:
        raise ActionMaskError("unique candidates including the CASH fallback are required")
    reasons: dict[str, tuple[str, ...]] = {}
    for candidate in candidates:
        blockers: list[str] = []
        if candidate.action_id != "CASH":
            assert candidate.instrument_id is not None and candidate.order_type is not None
            if candidate.instrument_id not in context.tradable_instruments:
                blockers.append("INSTRUMENT_NOT_TRADABLE")
            if candidate.order_type not in context.permitted_order_types:
                blockers.append("ORDER_TYPE_NOT_PERMITTED")
            expiry = context.contract_expiries.get(candidate.instrument_id)
            if candidate.requires_contract_expiry and expiry is None:
                blockers.append("CONTRACT_EXPIRY_MISSING")
            available_until = min(context.session_close, expiry) if expiry is not None else context.session_close
            if candidate.required_remaining_seconds > int((available_until - context.now).total_seconds()):
                blockers.append("INSUFFICIENT_REMAINING_TIME")
            if candidate.incremental_max_loss_inr > context.remaining_max_loss_inr:
                blockers.append("MAX_LOSS_BUDGET_EXCEEDED")
            if candidate.resulting_concentration_fraction > context.max_concentration_fraction:
                blockers.append("CONCENTRATION_LIMIT_EXCEEDED")
        reasons[candidate.action_id] = tuple(blockers)
    eligible = tuple(candidate.action_id for candidate in candidates if not reasons[candidate.action_id])
    if "CASH" not in eligible:
        raise ActionMaskError("CASH fallback must remain eligible under every risk mask")
    body = {"schema": "fb.learning.action_mask.v1", "context_sha256": context.context_sha256,
            "candidates": [[row.action_id, reasons[row.action_id]] for row in candidates],
            "eligible_actions": eligible}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode()).hexdigest()
    return ActionMaskReport(eligible, MappingProxyType(reasons), context.context_sha256,
                            digest, eligible == ("CASH",))


__all__ = ["ActionCandidate", "ActionMaskContext", "ActionMaskError", "ActionMaskReport", "build_action_mask"]
