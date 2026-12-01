from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import socket

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from financial_brain.forward_edge.approvals import (
    Approval, ApprovalReceiptStore, approval_signed_payload,
)
from financial_brain.forward_edge.broker_dry_run import (
    BrokerDryRunError, BrokerDryRunLedger, DryRunOrder, MarginEvidence,
    dry_run_scope_sha256, verify_dry_run_report,
)
from financial_brain.forward_edge.portfolio_risk import Limits

NOW = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
LIMITS = Limits(Decimal("1000000"), Decimal("800000"), Decimal("500000"), Decimal("700000"))


def _order(key: str = "order-1", *, quantity: int = 10) -> DryRunOrder:
    return DryRunOrder(key, "NSE:INFY", "BUY", quantity, Decimal("1000"))


def _margin(*, required="10000", available="20000", available_at=NOW - timedelta(minutes=1),
            valid_until=NOW + timedelta(minutes=5)) -> MarginEvidence:
    return MarginEvidence(Decimal(required), Decimal(available), "broker-margin-snapshot",
                          "a" * 64, available_at, valid_until)


def _signed_order_approval(private_key, *, order, margin):
    scope = dry_run_scope_sha256(order=order, limits=LIMITS,
                                 eligible_instruments=frozenset({"NSE:INFY", "NSE:RELIANCE"}),
                                 positions_inr={"NSE:RELIANCE": Decimal("50000")},
                                 sectors={"NSE:INFY": "IT", "NSE:RELIANCE": "ENERGY"},
                                 margin=margin)
    unsigned = Approval("BROKER_DRY_RUN", order.idempotency_key, scope, "owner-42", "human",
                        NOW - timedelta(minutes=1), NOW + timedelta(hours=1), "ADR-DRYRUN")
    signed = replace(unsigned, signature_b64=__import__("base64").b64encode(
        private_key.sign(approval_signed_payload(unsigned))).decode("ascii"))
    return signed, scope


def _run(ledger, approvals, order, margin, *, limits=LIMITS,
         positions=None, sectors=None):
    return ledger.verify(
        order=order, limits=limits,
        eligible_instruments=frozenset({"NSE:INFY", "NSE:RELIANCE"}),
        positions_inr=positions or {"NSE:RELIANCE": Decimal("50000")},
        sectors=sectors or {"NSE:INFY": "IT", "NSE:RELIANCE": "ENERGY"},
        margin=margin, approvals=approvals, now=NOW,
    )


def test_offline_dry_run_requires_signed_approval_and_records_idempotently(tmp_path, monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *_args, **_kwargs: pytest.fail(
        "offline dry-run must not open a network socket"))
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes_raw()
    approvals = ApprovalReceiptStore(tmp_path / "approvals.sqlite", trusted_actor_keys={"owner-42": public})
    order, margin = _order(), _margin()
    approval, _ = _signed_order_approval(private, order=order, margin=margin)
    approvals.append(approval, now=NOW)
    ledger = BrokerDryRunLedger(tmp_path / "dry-run.sqlite")
    first = _run(ledger, approvals, order, margin)
    second = _run(ledger, approvals, order, margin)
    assert first.status == "PASS" and first.reasons == ()
    assert first.approval_actor_id == "owner-42"
    assert first.approval_approved_at_utc == (NOW - timedelta(minutes=1)).isoformat()
    assert first.approval_expires_at_utc == (NOW + timedelta(hours=1)).isoformat()
    assert len(first.approval_signature_sha256) == 64
    assert first.evaluated_at_utc == NOW.isoformat()
    assert first.broker_orders is False and first.network_access is False
    assert first == second and verify_dry_run_report(first)
    with pytest.raises(BrokerDryRunError, match="different frozen order scope"):
        _run(ledger, approvals, _order(quantity=11), margin)
    ledger.close()
    approvals.close()


def test_dry_run_fails_closed_on_missing_approval_margin_or_exposure(tmp_path):
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes_raw()
    approvals = ApprovalReceiptStore(tmp_path / "approvals.sqlite", trusted_actor_keys={"owner-42": public})
    ledger = BrokerDryRunLedger(tmp_path / "dry-run.sqlite")

    no_approval = _run(ledger, approvals, _order("missing-approval"), _margin())
    assert no_approval.status == "BLOCKED"
    assert "SIGNED_HUMAN_APPROVAL_MISSING_OR_INVALID" in no_approval.reasons
    assert "OFFICIAL_MARGIN_EVIDENCE_MISSING" not in no_approval.reasons

    expired = _margin(valid_until=NOW - timedelta(seconds=1))
    expired_order = _order("expired-margin")
    signed, _ = _signed_order_approval(private, order=expired_order, margin=expired)
    approvals.append(signed, now=NOW)
    expired_report = _run(ledger, approvals, expired_order, expired)
    assert expired_report.status == "BLOCKED"
    assert "MARGIN_EVIDENCE_EXPIRED" in expired_report.reasons

    risk_order = _order("risk-breach", quantity=600)
    risk_margin = _margin(required="900000", available="1000000")
    signed, _ = _signed_order_approval(private, order=risk_order, margin=risk_margin)
    approvals.append(signed, now=NOW)
    risk = _run(ledger, approvals, risk_order, risk_margin)
    assert "PRETRADE_EXPOSURE_LIMIT_BREACH" in risk.reasons

    short_margin = _margin(required="30000", available="20000")
    margin_order = _order("margin-shortfall")
    signed, _ = _signed_order_approval(private, order=margin_order, margin=short_margin)
    approvals.append(signed, now=NOW)
    short = _run(ledger, approvals, margin_order, short_margin)
    assert "INSUFFICIENT_MARGIN" in short.reasons
    ledger.close()
    approvals.close()


def test_scope_changes_invalidate_exact_order_approval_and_report_tampering(tmp_path):
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes_raw()
    approvals = ApprovalReceiptStore(tmp_path / "approvals.sqlite", trusted_actor_keys={"owner-42": public})
    order, margin = _order("scope-change"), _margin()
    approval, _ = _signed_order_approval(private, order=order, margin=margin)
    approvals.append(approval, now=NOW)
    ledger = BrokerDryRunLedger(tmp_path / "dry-run.sqlite")
    changed = _run(ledger, approvals, order, margin, limits=Limits(
        Decimal("1000000"), Decimal("800000"), Decimal("400000"), Decimal("700000")))
    assert changed.status == "BLOCKED"
    assert "SIGNED_HUMAN_APPROVAL_MISSING_OR_INVALID" in changed.reasons
    assert not verify_dry_run_report(replace(changed, broker_orders=True))
    ledger.close()
    approvals.close()


def test_instrument_outside_frozen_eligible_universe_is_blocked(tmp_path):
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes_raw()
    approvals = ApprovalReceiptStore(tmp_path / "approvals.sqlite", trusted_actor_keys={"owner-42": public})
    ledger = BrokerDryRunLedger(tmp_path / "dry-run.sqlite")
    report = _run(ledger, approvals, DryRunOrder("outside-universe", "NSE:UNKNOWN", "BUY", 1,
                                                Decimal("100")), _margin())
    assert report.status == "BLOCKED"
    assert "INSTRUMENT_NOT_ELIGIBLE" in report.reasons
    assert "INSTRUMENT_SECTOR_UNKNOWN" in report.reasons
    ledger.close()
    approvals.close()


def test_invalid_order_margin_and_unknown_sector_are_rejected():
    with pytest.raises(BrokerDryRunError, match="venue-qualified"):
        DryRunOrder("x", "INFY", "BUY", 1, "100")
    with pytest.raises(BrokerDryRunError, match="positive INR"):
        DryRunOrder("x", "NSE:INFY", "BUY", 1, "NaN")
    with pytest.raises(BrokerDryRunError, match="expiry"):
        _margin(valid_until=NOW - timedelta(minutes=2), available_at=NOW - timedelta(minutes=1))
