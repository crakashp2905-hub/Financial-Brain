"""Cost/settlement hurdle for drift-triggered ETF and mutual-fund rebalances.

Caller-supplied benefit is treated as an estimate, never as demonstrated alpha. This
module only chooses REBALANCE or HOLD; it cannot create or authorize an order.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from enum import StrEnum


class RebalanceHurdleError(ValueError):
    """Invalid point-in-time estimate or missing rebalance cost evidence."""


class RebalanceAction(StrEnum):
    HOLD = "HOLD"
    REBALANCE = "REBALANCE"


def _money(value: Decimal | str | int, label: str) -> Decimal:
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise RebalanceHurdleError(f"{label} must be a finite INR amount") from exc
    if not amount.is_finite() or amount < 0:
        raise RebalanceHurdleError(f"{label} must be a non-negative finite INR amount")
    return amount


def _signed_amount(value: Decimal | str | int, label: str) -> Decimal:
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise RebalanceHurdleError(f"{label} must be a finite INR amount") from exc
    if not amount.is_finite():
        raise RebalanceHurdleError(f"{label} must be a finite INR amount")
    return amount


def _sha256(value: str, label: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise RebalanceHurdleError(f"{label} must be lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class RebalanceHurdleInput:
    decision_id: str
    as_of: datetime
    source_available_at: datetime
    source_id: str
    source_snapshot_sha256: str
    expected_improvement_inr: Decimal | str | int
    transaction_cost_inr: Decimal | str | int
    settlement_opportunity_cost_inr: Decimal | str | int
    exit_load_and_tax_inr: Decimal | str | int
    uncertainty_buffer_inr: Decimal | str | int
    settlement_lag_business_days: int

    def __post_init__(self) -> None:
        if (not self.decision_id.strip() or not self.source_id.strip()
                or self.decision_id.strip() != self.decision_id
                or self.source_id.strip() != self.source_id):
            raise RebalanceHurdleError("decision and source IDs are required and trimmed")
        if (not isinstance(self.as_of, datetime) or self.as_of.tzinfo is None
                or self.as_of.utcoffset() is None):
            raise RebalanceHurdleError("as_of must be timezone-aware")
        if (not isinstance(self.source_available_at, datetime)
                or self.source_available_at.tzinfo is None
                or self.source_available_at.utcoffset() is None
                or self.source_available_at > self.as_of):
            raise RebalanceHurdleError("source_available_at must be aware and no later than as_of")
        _sha256(self.source_snapshot_sha256, "source_snapshot_sha256")
        object.__setattr__(self, "expected_improvement_inr",
                           _signed_amount(self.expected_improvement_inr, "expected_improvement_inr"))
        for field in ("expected_improvement_inr", "transaction_cost_inr",
                      "settlement_opportunity_cost_inr", "exit_load_and_tax_inr",
                      "uncertainty_buffer_inr"):
            if field != "expected_improvement_inr":
                object.__setattr__(self, field, _money(getattr(self, field), field))
        if (type(self.settlement_lag_business_days) is not int
                or self.settlement_lag_business_days < 0):
            raise RebalanceHurdleError("settlement lag must be a non-negative business-day count")

    def body(self) -> dict[str, str | int]:
        return {
            "decision_id": self.decision_id,
            "as_of": self.as_of.astimezone(timezone.utc).isoformat(),
            "source_available_at": self.source_available_at.astimezone(timezone.utc).isoformat(),
            "source_id": self.source_id,
            "source_snapshot_sha256": self.source_snapshot_sha256,
            "expected_improvement_inr": str(self.expected_improvement_inr),
            "transaction_cost_inr": str(self.transaction_cost_inr),
            "settlement_opportunity_cost_inr": str(self.settlement_opportunity_cost_inr),
            "exit_load_and_tax_inr": str(self.exit_load_and_tax_inr),
            "uncertainty_buffer_inr": str(self.uncertainty_buffer_inr),
            "settlement_lag_business_days": self.settlement_lag_business_days,
        }


@dataclass(frozen=True, slots=True)
class RebalanceHurdleResult:
    action: RebalanceAction
    expected_improvement_inr: Decimal
    total_hurdle_inr: Decimal
    net_expected_improvement_inr: Decimal
    reasons: tuple[str, ...]
    evidence_sha256: str
    paper_only: bool = True
    orders_authorized: bool = False


def evaluate_rebalance_hurdle(value: RebalanceHurdleInput) -> RebalanceHurdleResult:
    """Choose REBALANCE only when estimated benefit strictly clears every explicit hurdle.

    All cost components are mandatory, so a caller must explicitly supply zero where a
    cost is absent. Equality is HOLD. The caller-supplied improvement estimate is not
    interpreted as validated alpha or a guaranteed outcome.
    """
    if not isinstance(value, RebalanceHurdleInput):
        raise RebalanceHurdleError("typed rebalance hurdle input is required")
    expected = _signed_amount(value.expected_improvement_inr, "expected_improvement_inr")
    transaction = _money(value.transaction_cost_inr, "transaction_cost_inr")
    settlement = _money(value.settlement_opportunity_cost_inr, "settlement_opportunity_cost_inr")
    exit_load_tax = _money(value.exit_load_and_tax_inr, "exit_load_and_tax_inr")
    uncertainty = _money(value.uncertainty_buffer_inr, "uncertainty_buffer_inr")
    hurdle = transaction + settlement + exit_load_tax + uncertainty
    net = expected - hurdle
    reasons: list[str] = []
    if expected <= 0:
        reasons.append("NO_POSITIVE_EXPECTED_IMPROVEMENT")
    if net <= 0:
        reasons.append("BENEFIT_DOES_NOT_CLEAR_COST_AND_SETTLEMENT_HURDLE")
    canonical = json.dumps(value.body(), sort_keys=True, separators=(",", ":"), allow_nan=False)
    return RebalanceHurdleResult(
        action=RebalanceAction.REBALANCE if not reasons else RebalanceAction.HOLD,
        expected_improvement_inr=expected,
        total_hurdle_inr=hurdle,
        net_expected_improvement_inr=net,
        reasons=tuple(reasons),
        evidence_sha256=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    )
