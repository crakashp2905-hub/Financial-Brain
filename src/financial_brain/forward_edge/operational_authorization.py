"""Signed, strategy-score-independent operational authorization for a paper session.

This gate binds source-backed capital, hard loss limits, a frozen session window and
explicit emergency actions to one human approval. ForwardSessionRunner enforces it for
LIVE_PAPER entries; other paper entry paths remain separately scoped work.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from .approvals import ApprovalError, ApprovalReceiptStore, approval_scope_sha256

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
REQUIRED_EMERGENCY_ACTIONS = (
    "DISABLE_NEW_ENTRIES", "CANCEL_WORKING_ORDERS", "RECONCILE_POSITIONS", "HUMAN_REVIEW_EXIT",
)
CAPITAL_SOURCE_KINDS = frozenset({"PAPER_LEDGER", "BROKER_CASH", "BROKER_MARGIN"})


class OperationalAuthorizationError(ValueError):
    """Malformed paper operational authorization or invalid signed approval."""


def _money(value: Decimal | str | int, name: str) -> Decimal:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise OperationalAuthorizationError(f"{name} must be a decimal INR amount") from exc
    if not amount.is_finite() or amount < 0:
        raise OperationalAuthorizationError(f"{name} must be finite and non-negative")
    return amount


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise OperationalAuthorizationError(f"{name} must be timezone aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class PaperOperationalPlan:
    plan_id: str
    session_id: str
    run_config_sha256: str
    strategy_id: str
    strategy_sha256: str
    capital_source_kind: str
    capital_source_id: str
    capital_source_sha256: str
    capital_available_inr: Decimal
    capital_evidence_available_at_utc: datetime
    capital_evidence_expires_at_utc: datetime
    allocated_capital_inr: Decimal
    max_loss_per_trade_inr: Decimal
    max_daily_loss_inr: Decimal
    max_drawdown_inr: Decimal
    freeze_at_utc: datetime
    session_start_utc: datetime
    session_end_utc: datetime
    emergency_runbook_id: str
    emergency_runbook_sha256: str
    emergency_actions: tuple[str, ...]

    def __post_init__(self) -> None:
        for name in ("plan_id", "session_id", "strategy_id", "capital_source_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or value.strip() != value:
                raise OperationalAuthorizationError(f"{name} is required")
        for name in ("run_config_sha256", "strategy_sha256", "capital_source_sha256",
                     "emergency_runbook_sha256"):
            if not isinstance(getattr(self, name), str) or not _SHA256.fullmatch(getattr(self, name)):
                raise OperationalAuthorizationError(f"{name} must be lowercase SHA-256")
        if (not isinstance(self.emergency_runbook_id, str) or not self.emergency_runbook_id.strip()
                or self.emergency_runbook_id.strip() != self.emergency_runbook_id):
            raise OperationalAuthorizationError("hashed emergency exit runbook identity is required")
        if not isinstance(self.capital_source_kind, str) or self.capital_source_kind not in CAPITAL_SOURCE_KINDS:
            raise OperationalAuthorizationError("capital source kind is not supported")
        for name in ("capital_available_inr", "allocated_capital_inr", "max_loss_per_trade_inr",
                     "max_daily_loss_inr", "max_drawdown_inr"):
            value = _money(getattr(self, name), name)
            object.__setattr__(self, name, value)
        if (self.capital_available_inr <= 0 or self.allocated_capital_inr <= 0
                or self.allocated_capital_inr > self.capital_available_inr):
            raise OperationalAuthorizationError("allocated capital must be positive and within sourced availability")
        if not (Decimal(0) < self.max_loss_per_trade_inr <= self.max_daily_loss_inr
                <= self.max_drawdown_inr <= self.allocated_capital_inr):
            raise OperationalAuthorizationError("loss limits must satisfy trade <= daily <= drawdown <= capital")
        available = _utc(self.capital_evidence_available_at_utc, "capital evidence availability")
        expires = _utc(self.capital_evidence_expires_at_utc, "capital evidence expiry")
        frozen = _utc(self.freeze_at_utc, "freeze time")
        start = _utc(self.session_start_utc, "session start")
        end = _utc(self.session_end_utc, "session end")
        if not available < expires or available > frozen or not frozen < start < end:
            raise OperationalAuthorizationError("evidence, freeze and session time ordering is invalid")
        if expires < end:
            raise OperationalAuthorizationError("capital-source evidence must remain valid through the session")
        actions = self.emergency_actions
        if (not isinstance(actions, tuple) or any(not isinstance(action, str) for action in actions)
                or len(actions) != len(REQUIRED_EMERGENCY_ACTIONS)
                or set(actions) != set(REQUIRED_EMERGENCY_ACTIONS)):
            raise OperationalAuthorizationError("all required emergency actions must be explicitly declared once")

    def scope(self) -> dict[str, Any]:
        """Canonical exact scope for the human signature; no validation score is accepted here."""
        return {
            "schema": "fb.paper_operational_authorization.v1", "plan_id": self.plan_id,
            "session_id": self.session_id, "run_config_sha256": self.run_config_sha256,
            "strategy_id": self.strategy_id, "strategy_sha256": self.strategy_sha256,
            "capital_source_kind": self.capital_source_kind, "capital_source_id": self.capital_source_id,
            "capital_source_sha256": self.capital_source_sha256,
            "capital_available_inr": str(self.capital_available_inr),
            "capital_evidence_available_at_utc": _utc(self.capital_evidence_available_at_utc, "capital evidence availability").isoformat(),
            "capital_evidence_expires_at_utc": _utc(self.capital_evidence_expires_at_utc, "capital evidence expiry").isoformat(),
            "allocated_capital_inr": str(self.allocated_capital_inr),
            "max_loss_per_trade_inr": str(self.max_loss_per_trade_inr),
            "max_daily_loss_inr": str(self.max_daily_loss_inr),
            "max_drawdown_inr": str(self.max_drawdown_inr),
            "freeze_at_utc": _utc(self.freeze_at_utc, "freeze time").isoformat(),
            "session_start_utc": _utc(self.session_start_utc, "session start").isoformat(),
            "session_end_utc": _utc(self.session_end_utc, "session end").isoformat(),
            "emergency_runbook_id": self.emergency_runbook_id,
            "emergency_runbook_sha256": self.emergency_runbook_sha256,
            "emergency_actions": list(self.emergency_actions),
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "PaperOperationalPlan":
        """Parse the canonical JSON plan emitted in an owner-reviewed authorization file."""
        expected = {
            "schema", "plan_id", "session_id", "run_config_sha256", "strategy_id", "strategy_sha256",
            "capital_source_kind", "capital_source_id", "capital_source_sha256", "capital_available_inr",
            "capital_evidence_available_at_utc", "capital_evidence_expires_at_utc", "allocated_capital_inr",
            "max_loss_per_trade_inr", "max_daily_loss_inr", "max_drawdown_inr", "freeze_at_utc",
            "session_start_utc", "session_end_utc", "emergency_runbook_id", "emergency_runbook_sha256",
            "emergency_actions",
        }
        if not isinstance(value, dict) or set(value) != expected or value.get("schema") != "fb.paper_operational_authorization.v1":
            raise OperationalAuthorizationError("operational plan fields or schema are invalid")
        try:
            return cls(
                plan_id=value["plan_id"], session_id=value["session_id"],
                run_config_sha256=value["run_config_sha256"], strategy_id=value["strategy_id"],
                strategy_sha256=value["strategy_sha256"], capital_source_kind=value["capital_source_kind"],
                capital_source_id=value["capital_source_id"], capital_source_sha256=value["capital_source_sha256"],
                capital_available_inr=Decimal(str(value["capital_available_inr"])),
                capital_evidence_available_at_utc=datetime.fromisoformat(value["capital_evidence_available_at_utc"]),
                capital_evidence_expires_at_utc=datetime.fromisoformat(value["capital_evidence_expires_at_utc"]),
                allocated_capital_inr=Decimal(str(value["allocated_capital_inr"])),
                max_loss_per_trade_inr=Decimal(str(value["max_loss_per_trade_inr"])),
                max_daily_loss_inr=Decimal(str(value["max_daily_loss_inr"])),
                max_drawdown_inr=Decimal(str(value["max_drawdown_inr"])),
                freeze_at_utc=datetime.fromisoformat(value["freeze_at_utc"]),
                session_start_utc=datetime.fromisoformat(value["session_start_utc"]),
                session_end_utc=datetime.fromisoformat(value["session_end_utc"]),
                emergency_runbook_id=value["emergency_runbook_id"],
                emergency_runbook_sha256=value["emergency_runbook_sha256"],
                emergency_actions=tuple(value["emergency_actions"]),
            )
        except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
            raise OperationalAuthorizationError("operational plan values are invalid") from exc

    @property
    def scope_sha256(self) -> str:
        return approval_scope_sha256(self.scope())


@dataclass(frozen=True, slots=True)
class OperationalAuthorization:
    authorized: bool
    plan_id: str
    scope_sha256: str
    reasons: tuple[str, ...]
    actor_id: str | None
    approval_expires_at_utc: str | None
    approval_signature_sha256: str | None
    capital_source_sha256: str
    broker_orders: bool = False


def authorize_paper_session(plan: PaperOperationalPlan, *, approvals: ApprovalReceiptStore,
                            now: datetime) -> OperationalAuthorization:
    """Require exact signed human approval and current capital evidence before paper start.

    Authorization is independent from backtest/validation scores and is not a broker ticket.
    """
    if not isinstance(plan, PaperOperationalPlan) or not isinstance(approvals, ApprovalReceiptStore):
        raise OperationalAuthorizationError("typed paper plan and trusted signed approval store are required")
    now_utc = _utc(now, "authorization clock")
    start = _utc(plan.session_start_utc, "session start")
    end = _utc(plan.session_end_utc, "session end")
    frozen = _utc(plan.freeze_at_utc, "freeze time")
    evidence_at = _utc(plan.capital_evidence_available_at_utc, "capital evidence availability")
    evidence_expires = _utc(plan.capital_evidence_expires_at_utc, "capital evidence expiry")
    reasons: list[str] = []
    if now_utc < frozen:
        reasons.append("PLAN_NOT_FROZEN")
    if now_utc < evidence_at:
        reasons.append("CAPITAL_EVIDENCE_NOT_YET_AVAILABLE")
    elif now_utc >= evidence_expires:
        reasons.append("CAPITAL_EVIDENCE_EXPIRED")
    if now_utc < start or now_utc >= end:
        reasons.append("OUTSIDE_APPROVED_SESSION_WINDOW")
    approval = None
    try:
        approval = approvals.find(kind="PAPER_SESSION_OPERATIONS", subject=plan.plan_id,
                                  scope_sha256=plan.scope_sha256, now=now_utc)
    except ApprovalError:
        approval = None
    if approval is None:
        reasons.append("SIGNED_HUMAN_OPERATIONAL_APPROVAL_MISSING_OR_INVALID")
    else:
        if _utc(approval.expires_at_utc, "approval expiry") < end:
            reasons.append("HUMAN_APPROVAL_EXPIRES_BEFORE_SESSION_END")
        if _utc(approval.approved_at_utc, "approval time") < frozen:
            reasons.append("HUMAN_APPROVAL_PRECEDES_PLAN_FREEZE")
    if reasons:
        return OperationalAuthorization(
            False, plan.plan_id, plan.scope_sha256, tuple(reasons), approval.actor_id if approval else None,
            approval.expires_at_utc.astimezone(timezone.utc).isoformat() if approval else None,
            hashlib.sha256(approval.signature_b64.encode("ascii")).hexdigest()
            if approval is not None and approval.signature_b64 is not None else None,
            plan.capital_source_sha256)
    assert approval is not None and approval.signature_b64 is not None
    return OperationalAuthorization(
        True, plan.plan_id, plan.scope_sha256, (), approval.actor_id,
        approval.expires_at_utc.astimezone(timezone.utc).isoformat(),
        hashlib.sha256(approval.signature_b64.encode("ascii")).hexdigest(),
        plan.capital_source_sha256)


def verify_operational_authorization(receipt: OperationalAuthorization) -> bool:
    """Reject edited receipts and any claim of physical broker activity."""
    if (not isinstance(receipt, OperationalAuthorization) or receipt.broker_orders is not False
            or not isinstance(receipt.authorized, bool) or not isinstance(receipt.reasons, tuple)
            or not isinstance(receipt.scope_sha256, str) or not _SHA256.fullmatch(receipt.scope_sha256)
            or not isinstance(receipt.capital_source_sha256, str)
            or not _SHA256.fullmatch(receipt.capital_source_sha256)):
        return False
    if receipt.authorized:
        return (not receipt.reasons and bool(receipt.actor_id and receipt.approval_expires_at_utc)
                and isinstance(receipt.approval_signature_sha256, str)
                and _SHA256.fullmatch(receipt.approval_signature_sha256) is not None)
    return bool(receipt.reasons)


def receipt_sha256(receipt: OperationalAuthorization) -> str:
    """Stable hash of the plain authorization receipt."""
    body = {name: getattr(receipt, name) for name in receipt.__dataclass_fields__}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()
