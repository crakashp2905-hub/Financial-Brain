"""Offline broker-order preflight with durable idempotency and no network path.

This module verifies an order proposal against locally supplied frozen limits,
source-hashed margin evidence, and a signed human approval. It never submits an
order and reports ``broker_orders=False`` for every result.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Mapping

from .approvals import ApprovalError, ApprovalReceiptStore, approval_scope_sha256
from .portfolio_risk import Limits, RiskError, check_batch

_SHA = re.compile(r"^[0-9a-f]{64}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class BrokerDryRunError(ValueError):
    """Invalid offline order preflight input or conflicting idempotency key."""


@dataclass(frozen=True, slots=True)
class DryRunOrder:
    idempotency_key: str
    instrument: str
    side: str
    quantity: int
    reference_price_inr: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.idempotency_key, str) or not _ID.fullmatch(self.idempotency_key):
            raise BrokerDryRunError("order idempotency key is required and must be a safe identifier")
        if not isinstance(self.instrument, str) or not self.instrument.strip() or ":" not in self.instrument:
            raise BrokerDryRunError("venue-qualified instrument is required")
        if self.side not in {"BUY", "SELL"}:
            raise BrokerDryRunError("order side must be BUY or SELL")
        if type(self.quantity) is not int or self.quantity < 1:
            raise BrokerDryRunError("order quantity must be a positive integer")
        try:
            price = Decimal(str(self.reference_price_inr))
        except (InvalidOperation, ValueError) as exc:
            raise BrokerDryRunError("reference price must be finite positive INR") from exc
        if not price.is_finite() or price <= 0:
            raise BrokerDryRunError("reference price must be finite positive INR")
        object.__setattr__(self, "reference_price_inr", price)

    @property
    def notional_inr(self) -> Decimal:
        return self.reference_price_inr * self.quantity


@dataclass(frozen=True, slots=True)
class MarginEvidence:
    required_inr: Decimal
    available_inr: Decimal
    source_id: str
    source_sha256: str
    available_at_utc: datetime
    valid_until_utc: datetime

    def __post_init__(self) -> None:
        for field in ("required_inr", "available_inr"):
            try:
                amount = Decimal(str(getattr(self, field)))
            except (InvalidOperation, ValueError) as exc:
                raise BrokerDryRunError(f"margin {field} must be finite nonnegative INR") from exc
            if not amount.is_finite() or amount < 0:
                raise BrokerDryRunError(f"margin {field} must be finite nonnegative INR")
            object.__setattr__(self, field, amount)
        if not isinstance(self.source_id, str) or not self.source_id.strip():
            raise BrokerDryRunError("margin evidence source identity is required")
        if not isinstance(self.source_sha256, str) or not _SHA.fullmatch(self.source_sha256):
            raise BrokerDryRunError("margin evidence requires lowercase SHA-256")
        if any(value.tzinfo is None or value.utcoffset() is None
               for value in (self.available_at_utc, self.valid_until_utc)):
            raise BrokerDryRunError("margin availability and expiry timestamps must be timezone-aware")
        if self.valid_until_utc <= self.available_at_utc:
            raise BrokerDryRunError("margin evidence expiry must follow its availability time")


@dataclass(frozen=True, slots=True)
class DryRunReport:
    idempotency_key: str
    scope_sha256: str
    report_sha256: str
    evaluated_at_utc: str
    status: str
    reasons: tuple[str, ...]
    approval_actor_id: str | None
    approval_approved_at_utc: str | None
    approval_expires_at_utc: str | None
    approval_signature_sha256: str | None
    broker_orders: bool = False
    network_access: bool = False


def dry_run_scope_sha256(*, order: DryRunOrder, limits: Limits,
                         eligible_instruments: frozenset[str],
                         positions_inr: Mapping[str, Decimal | str | int],
                         sectors: Mapping[str, str], margin: MarginEvidence | None) -> str:
    """Hash the exact order, risk context, and margin evidence requiring owner approval."""
    body = {
        "schema": "fb.forward_edge.broker_dry_run_scope.v1",
        "order": {"idempotency_key": order.idempotency_key, "instrument": order.instrument,
                  "side": order.side, "quantity": order.quantity,
                  "reference_price_inr": str(order.reference_price_inr)},
        "limits": {name: str(getattr(limits, name)) for name in
                   ("max_gross", "max_net", "max_single_name", "max_sector")},
        "eligible_instruments": sorted(eligible_instruments),
        "positions_inr": {key: str(Decimal(str(value))) for key, value in sorted(positions_inr.items())},
        "sectors": dict(sorted(sectors.items())),
        "margin": None if margin is None else {
            "required_inr": str(margin.required_inr), "available_inr": str(margin.available_inr),
            "source_id": margin.source_id, "source_sha256": margin.source_sha256,
            "available_at_utc": margin.available_at_utc.astimezone(timezone.utc).isoformat(),
            "valid_until_utc": margin.valid_until_utc.astimezone(timezone.utc).isoformat(),
        },
    }
    return approval_scope_sha256(body)


class BrokerDryRunLedger:
    """Append-only local idempotency ledger. It has no network or broker client."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(self.path), isolation_level=None, timeout=30)
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.execute("""CREATE TABLE IF NOT EXISTS dry_run_results (
            idempotency_key TEXT PRIMARY KEY,
            scope_sha256 TEXT NOT NULL,
            report_json TEXT NOT NULL,
            report_sha256 TEXT NOT NULL
        )""")
        self._con.execute("""CREATE TRIGGER IF NOT EXISTS dry_run_results_no_update
            BEFORE UPDATE ON dry_run_results BEGIN SELECT RAISE(ABORT, 'dry-run rows are immutable'); END""")
        self._con.execute("""CREATE TRIGGER IF NOT EXISTS dry_run_results_no_delete
            BEFORE DELETE ON dry_run_results BEGIN SELECT RAISE(ABORT, 'dry-run rows are immutable'); END""")

    def close(self) -> None:
        self._con.close()

    def verify(self, *, order: DryRunOrder, limits: Limits,
               eligible_instruments: frozenset[str],
               positions_inr: Mapping[str, Decimal | str | int], sectors: Mapping[str, str],
               margin: MarginEvidence | None, approvals: ApprovalReceiptStore,
               now: datetime) -> DryRunReport:
        """Return an idempotent offline preflight; never call a broker or emit an order."""
        if not isinstance(order, DryRunOrder) or not isinstance(limits, Limits):
            raise BrokerDryRunError("typed order and portfolio limits are required")
        if now.tzinfo is None or now.utcoffset() is None:
            raise BrokerDryRunError("dry-run evaluation time must be timezone-aware")
        if not isinstance(approvals, ApprovalReceiptStore):
            raise BrokerDryRunError("trusted signed approval receipt store is required")
        if not isinstance(positions_inr, Mapping) or not isinstance(sectors, Mapping):
            raise BrokerDryRunError("typed current positions and instrument sectors are required")
        if (not isinstance(eligible_instruments, frozenset) or not eligible_instruments
                or any(not isinstance(item, str) or not item.strip() for item in eligible_instruments)):
            raise BrokerDryRunError("frozen nonempty eligible instrument set is required")
        if not isinstance(margin, MarginEvidence) and margin is not None:
            raise BrokerDryRunError("typed point-in-time margin evidence is required")
        if any(not isinstance(symbol, str) or not symbol.strip()
               or not isinstance(sector, str) or not sector.strip() for symbol, sector in sectors.items()):
            raise BrokerDryRunError("sector classifications must have nonempty instrument and sector names")
        if set(positions_inr) - set(sectors):
            raise BrokerDryRunError("every existing position requires a named sector classification")
        if order.instrument in eligible_instruments and order.instrument not in sectors:
            raise BrokerDryRunError("eligible order instrument requires a named sector classification")
        for amount in (limits.max_gross, limits.max_net, limits.max_single_name, limits.max_sector):
            if not isinstance(amount, Decimal) or not amount.is_finite() or amount < 0:
                raise BrokerDryRunError("all portfolio limits must be finite nonnegative Decimals")
        normalized_positions: dict[str, Decimal] = {}
        for symbol, raw_amount in positions_inr.items():
            try:
                amount = Decimal(str(raw_amount))
            except (InvalidOperation, ValueError) as exc:
                raise BrokerDryRunError("position exposures must be finite INR values") from exc
            if not isinstance(symbol, str) or not symbol.strip() or not amount.is_finite():
                raise BrokerDryRunError("position exposures must be finite INR values")
            normalized_positions[symbol] = amount
        scope_hash = dry_run_scope_sha256(order=order, limits=limits,
                                          eligible_instruments=eligible_instruments,
                                          positions_inr=positions_inr, sectors=sectors, margin=margin)
        self._con.execute("BEGIN IMMEDIATE")
        try:
            prior = self._con.execute(
                "SELECT scope_sha256,report_json,report_sha256 FROM dry_run_results WHERE idempotency_key=?",
                [order.idempotency_key]).fetchone()
            if prior is not None:
                if prior[0] != scope_hash:
                    raise BrokerDryRunError("idempotency key was already used for a different frozen order scope")
                report = _report_from_json(prior[1])
                if report.report_sha256 != prior[2] or not verify_dry_run_report(report):
                    raise BrokerDryRunError("stored dry-run result failed integrity verification")
                self._con.execute("COMMIT")
                return report

            reasons: list[str] = []
            if order.instrument not in eligible_instruments:
                reasons.append("INSTRUMENT_NOT_ELIGIBLE")
            if order.instrument not in sectors:
                reasons.append("INSTRUMENT_SECTOR_UNKNOWN")
            approval_actor: str | None = None
            approval_approved: str | None = None
            approval_expires: str | None = None
            approval_signature_hash: str | None = None
            try:
                approval = approvals.find(kind="BROKER_DRY_RUN", subject=order.idempotency_key,
                                          scope_sha256=scope_hash, now=now)
                if approval is None:
                    reasons.append("SIGNED_HUMAN_APPROVAL_MISSING_OR_INVALID")
                else:
                    approval_actor = approval.actor_id
                    approval_approved = approval.approved_at_utc.astimezone(timezone.utc).isoformat()
                    approval_expires = approval.expires_at_utc.astimezone(timezone.utc).isoformat()
                    approval_signature_hash = hashlib.sha256(
                        str(approval.signature_b64).encode("ascii")).hexdigest()
            except ApprovalError:
                reasons.append("SIGNED_HUMAN_APPROVAL_MISSING_OR_INVALID")
            try:
                verdicts = check_batch(
                    limits,
                    [{"symbol": order.instrument, "side": order.side,
                      "notional": order.notional_inr}],
                    normalized_positions,
                    dict(sectors),
                )
                if not verdicts or verdicts[0]["decision"] != "ALLOW":
                    reasons.append("PRETRADE_EXPOSURE_LIMIT_BREACH")
            except (RiskError, ArithmeticError, ValueError):
                reasons.append("PRETRADE_EXPOSURE_CONTEXT_INVALID")
            if margin is None:
                reasons.append("OFFICIAL_MARGIN_EVIDENCE_MISSING")
            else:
                available_at = margin.available_at_utc.astimezone(timezone.utc)
                now_utc = now.astimezone(timezone.utc)
                if available_at > now_utc:
                    reasons.append("MARGIN_EVIDENCE_NOT_YET_AVAILABLE")
                elif now_utc >= margin.valid_until_utc.astimezone(timezone.utc):
                    reasons.append("MARGIN_EVIDENCE_EXPIRED")
                elif margin.required_inr > margin.available_inr:
                    reasons.append("INSUFFICIENT_MARGIN")
            body = {"schema": "fb.forward_edge.broker_dry_run_report.v1",
                    "idempotency_key": order.idempotency_key, "scope_sha256": scope_hash,
                    "evaluated_at_utc": now.astimezone(timezone.utc).isoformat(),
                    "status": "PASS" if not reasons else "BLOCKED",
                    "reasons": reasons, "approval_actor_id": approval_actor,
                    "approval_approved_at_utc": approval_approved,
                    "approval_expires_at_utc": approval_expires,
                    "approval_signature_sha256": approval_signature_hash,
                    "broker_orders": False, "network_access": False}
            report_hash = _digest(body)
            report = DryRunReport(order.idempotency_key, scope_hash, report_hash,
                                  str(body["evaluated_at_utc"]),
                                  str(body["status"]), tuple(reasons), approval_actor,
                                  approval_approved, approval_expires, approval_signature_hash)
            self._con.execute("INSERT INTO dry_run_results VALUES (?,?,?,?)",
                              [order.idempotency_key, scope_hash,
                               json.dumps(body, sort_keys=True, separators=(",", ":")), report_hash])
            self._con.execute("COMMIT")
            return report
        except Exception:
            if self._con.in_transaction:
                self._con.execute("ROLLBACK")
            raise


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()


def _report_from_json(payload: str) -> DryRunReport:
    body = json.loads(payload)
    return DryRunReport(body["idempotency_key"], body["scope_sha256"], _digest(body),
                        body["evaluated_at_utc"],
                        body["status"], tuple(body["reasons"]), body["approval_actor_id"],
                        body["approval_approved_at_utc"], body["approval_expires_at_utc"],
                        body["approval_signature_sha256"],
                        body["broker_orders"], body["network_access"])


def verify_dry_run_report(report: DryRunReport) -> bool:
    if (not isinstance(report, DryRunReport) or report.broker_orders is not False
            or report.network_access is not False or report.status not in {"PASS", "BLOCKED"}
            or not isinstance(report.reasons, tuple)):
        return False
    approval_fields = (report.approval_actor_id, report.approval_approved_at_utc,
                       report.approval_expires_at_utc, report.approval_signature_sha256)
    if any(value is not None for value in approval_fields) and not all(
            isinstance(value, str) and value for value in approval_fields):
        return False
    if (report.approval_signature_sha256 is not None
            and not _SHA.fullmatch(report.approval_signature_sha256)):
        return False
    body = {"schema": "fb.forward_edge.broker_dry_run_report.v1",
            "idempotency_key": report.idempotency_key, "scope_sha256": report.scope_sha256,
            "evaluated_at_utc": report.evaluated_at_utc,
            "status": report.status, "reasons": list(report.reasons),
            "approval_actor_id": report.approval_actor_id,
            "approval_approved_at_utc": report.approval_approved_at_utc,
            "approval_expires_at_utc": report.approval_expires_at_utc,
            "approval_signature_sha256": report.approval_signature_sha256,
            "broker_orders": False, "network_access": False}
    try:
        return _digest(body) == report.report_sha256 and bool(_SHA.fullmatch(report.scope_sha256))
    except (TypeError, ValueError):
        return False


__all__ = ["BrokerDryRunError", "BrokerDryRunLedger", "DryRunOrder", "DryRunReport",
           "MarginEvidence", "dry_run_scope_sha256", "verify_dry_run_report"]
