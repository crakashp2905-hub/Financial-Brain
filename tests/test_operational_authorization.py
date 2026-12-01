from __future__ import annotations

import base64
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from financial_brain.forward_edge.approvals import Approval, ApprovalReceiptStore, approval_signed_payload
from financial_brain.forward_edge.operational_authorization import (
    OperationalAuthorizationError, PaperOperationalPlan, REQUIRED_EMERGENCY_ACTIONS,
    authorize_paper_session, verify_operational_authorization,
)

NOW = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)


def _plan(**changes) -> PaperOperationalPlan:
    values = {
        "plan_id": "paper-session-1", "session_id": "session-1", "run_config_sha256": "d" * 64,
        "strategy_id": "momentum-v2", "strategy_sha256": "a" * 64,
        "capital_source_kind": "PAPER_LEDGER", "capital_source_id": "paper-account-1",
        "capital_source_sha256": "b" * 64, "capital_available_inr": Decimal("100000"),
        "capital_evidence_available_at_utc": NOW - timedelta(minutes=20),
        "capital_evidence_expires_at_utc": NOW + timedelta(hours=3),
        "allocated_capital_inr": Decimal("50000"), "max_loss_per_trade_inr": Decimal("500"),
        "max_daily_loss_inr": Decimal("1500"), "max_drawdown_inr": Decimal("5000"),
        "freeze_at_utc": NOW - timedelta(minutes=10), "session_start_utc": NOW,
        "session_end_utc": NOW + timedelta(hours=2), "emergency_runbook_id": "emergency-exit-v1",
        "emergency_runbook_sha256": "c" * 64, "emergency_actions": REQUIRED_EMERGENCY_ACTIONS,
    }
    values.update(changes)
    return PaperOperationalPlan(**values)


def _approval(plan, key):
    unsigned = Approval("PAPER_SESSION_OPERATIONS", plan.plan_id, plan.scope_sha256,
                        "owner-17", "human", NOW - timedelta(minutes=5),
                        NOW + timedelta(hours=3), "OPS-REVIEW-1")
    return replace(unsigned, signature_b64=base64.b64encode(
        key.sign(approval_signed_payload(unsigned))).decode("ascii"))


def test_operational_authorization_binds_human_capital_losses_freeze_and_emergency_plan(tmp_path):
    key = Ed25519PrivateKey.generate()
    store = ApprovalReceiptStore(tmp_path / "approvals.sqlite",
                                 trusted_actor_keys={"owner-17": key.public_key().public_bytes_raw()})
    plan = _plan()
    store.append(_approval(plan, key), now=NOW)

    receipt = authorize_paper_session(plan, approvals=store, now=NOW)
    assert receipt.authorized and receipt.reasons == ()
    assert receipt.actor_id == "owner-17"
    assert receipt.capital_source_sha256 == "b" * 64
    assert receipt.broker_orders is False
    assert verify_operational_authorization(receipt)
    assert not verify_operational_authorization(replace(receipt, broker_orders=True))
    store.close()


def test_operational_authorization_fails_closed_on_missing_or_changed_human_scope(tmp_path):
    key = Ed25519PrivateKey.generate()
    store = ApprovalReceiptStore(tmp_path / "approvals.sqlite",
                                 trusted_actor_keys={"owner-17": key.public_key().public_bytes_raw()})
    plan = _plan()
    missing = authorize_paper_session(plan, approvals=store, now=NOW)
    assert not missing.authorized
    assert "SIGNED_HUMAN_OPERATIONAL_APPROVAL_MISSING_OR_INVALID" in missing.reasons

    store.append(_approval(plan, key), now=NOW)
    altered = _plan(max_daily_loss_inr=Decimal("1200"))
    changed = authorize_paper_session(altered, approvals=store, now=NOW)
    assert not changed.authorized
    assert "SIGNED_HUMAN_OPERATIONAL_APPROVAL_MISSING_OR_INVALID" in changed.reasons
    store.close()


def test_expired_capital_evidence_and_pre_freeze_requests_are_blocked(tmp_path):
    key = Ed25519PrivateKey.generate()
    store = ApprovalReceiptStore(tmp_path / "approvals.sqlite",
                                 trusted_actor_keys={"owner-17": key.public_key().public_bytes_raw()})
    stale = _plan(capital_evidence_expires_at_utc=NOW + timedelta(hours=2))
    store.append(_approval(stale, key), now=NOW)
    expired = authorize_paper_session(stale, approvals=store, now=NOW + timedelta(hours=2, minutes=1))
    assert not expired.authorized
    assert "CAPITAL_EVIDENCE_EXPIRED" in expired.reasons

    unfrozen = _plan(plan_id="future-freeze", freeze_at_utc=NOW + timedelta(minutes=5),
                     session_start_utc=NOW + timedelta(minutes=10),
                     session_end_utc=NOW + timedelta(hours=2))
    store.append(_approval(unfrozen, key), now=NOW)
    too_early = authorize_paper_session(unfrozen, approvals=store, now=NOW)
    assert not too_early.authorized
    assert "PLAN_NOT_FROZEN" in too_early.reasons
    store.close()


def test_loss_caps_and_all_emergency_actions_are_mandatory():
    try:
        _plan(max_daily_loss_inr=Decimal("400"))
    except OperationalAuthorizationError as exc:
        assert "trade <= daily" in str(exc)
    else:
        raise AssertionError("daily loss below per-trade cap must be rejected")

    try:
        _plan(emergency_actions=("DISABLE_NEW_ENTRIES", "CANCEL_WORKING_ORDERS"))
    except OperationalAuthorizationError as exc:
        assert "emergency actions" in str(exc)
    else:
        raise AssertionError("incomplete emergency procedure must be rejected")


def test_validation_score_is_not_an_operational_authorization_input():
    plan = _plan()
    assert "score" not in plan.scope()
    assert "validation" not in plan.scope()
