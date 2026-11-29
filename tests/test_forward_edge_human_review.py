from datetime import date, datetime, timedelta, timezone
from dataclasses import replace
import base64

import pytest

from financial_brain.forward_edge.approvals import (
    Approval, ApprovalError, ApprovalReceiptStore, approval_signed_payload,
)
from financial_brain.forward_edge.options_risk import (
    OptionLegQuote, OptionsRiskError, evaluate_defined_risk_legs,
    options_risk_review_scope_sha256,
)
from financial_brain.forward_edge.source_enrollment import (
    SourceEnrollmentError, authorize_source_enrollment, source_enrollment_scope_sha256,
)

NOW = datetime(2026, 11, 15, 4, 0, tzinfo=timezone.utc)


def _approval(kind: str, subject: str, scope: str, *, actor: str = "owner-42") -> Approval:
    return Approval(kind, subject, scope, actor, "human", NOW - timedelta(minutes=1),
                    NOW + timedelta(hours=1), "ADR-0042")


def _source_scope(**overrides) -> dict:
    fields = {
        "provider_id": "NSE", "dataset": "bhavcopy_cm", "product": "official bhavcopy",
        "license_basis": "exchange terms reviewed", "permitted_use": "personal research",
        "storage_policy": "private local archive", "redistribution_policy": "no redistribution",
    }
    fields.update(overrides)
    return fields


def test_new_source_requires_human_approval_bound_to_all_material_terms() -> None:
    fields = _source_scope()
    scope = source_enrollment_scope_sha256(**fields)
    with pytest.raises(SourceEnrollmentError, match="human"):
        authorize_source_enrollment(**fields, approval=None, now=NOW)
    result = authorize_source_enrollment(
        **fields, approval=_approval("DATA_SOURCE_ENROLLMENT", "NSE:bhavcopy_cm", scope), now=NOW)
    assert result.approval_actor_id == "owner-42"
    assert result.approval_scope_sha256 == scope


def test_source_scope_change_or_automated_approval_is_rejected() -> None:
    fields = _source_scope()
    scope = source_enrollment_scope_sha256(**fields)
    fields["redistribution_policy"] = "redistribute"
    with pytest.raises(SourceEnrollmentError, match="stale approval"):
        authorize_source_enrollment(**fields,
                                    approval=_approval("DATA_SOURCE_ENROLLMENT", "NSE:bhavcopy_cm", scope),
                                    now=NOW)
    scope = source_enrollment_scope_sha256(**fields)
    with pytest.raises(SourceEnrollmentError, match="non-human"):
        authorize_source_enrollment(
            **fields,
            approval=_approval("DATA_SOURCE_ENROLLMENT", "NSE:bhavcopy_cm", scope, actor="agent:reviewer"),
            now=NOW)


def test_unbounded_short_option_risk_requires_exact_human_review() -> None:
    short = OptionLegQuote("short", "SELL", 2, "NIFTY26NOV25000CE", "NIFTY", "CE", 25000,
                           date(2026, 11, 26), 75, NOW, 60, 61, 1000, 1000)
    legs, order = (short,), ("short",)
    kwargs = dict(legs=legs, quantity=75, as_of=NOW, leg_order=order, max_quote_age_seconds=30)
    with pytest.raises(OptionsRiskError, match="human HIGH_RISK_DERIVATIVE"):
        evaluate_defined_risk_legs(**kwargs)
    scope = options_risk_review_scope_sha256(legs=legs, quantity=75, leg_order=order)
    approval = _approval("HIGH_RISK_DERIVATIVE", "NIFTY:2026-11-26", scope)
    report = evaluate_defined_risk_legs(**kwargs, high_risk_approval=approval)
    assert report["high_risk"] is True
    assert report["human_review_status"] == "APPROVED_FOR_RESEARCH_ONLY"
    assert report["economic_max_loss_inr"] is None


def test_high_risk_approval_does_not_transfer_to_an_altered_order() -> None:
    short = OptionLegQuote("short", "SELL", 2, "NIFTY26NOV25000CE", "NIFTY", "CE", 25000,
                           date(2026, 11, 26), 75, NOW, 60, 61, 1000, 1000)
    scope = options_risk_review_scope_sha256(legs=(short,), quantity=75, leg_order=("short",))
    approval = _approval("HIGH_RISK_DERIVATIVE", "NIFTY:2026-11-26", scope)
    with pytest.raises(OptionsRiskError, match="stale approval"):
        evaluate_defined_risk_legs(legs=(short,), quantity=150, as_of=NOW, leg_order=("short",),
                                   max_quote_age_seconds=30, high_risk_approval=approval)


def test_approval_scope_rejects_non_finite_json() -> None:
    from financial_brain.forward_edge.approvals import approval_scope_sha256

    with pytest.raises(ApprovalError):
        approval_scope_sha256({"bad": float("nan")})


def _signed_approval(private_key, *, kind: str, subject: str, scope: str) -> Approval:
    unsigned = _approval(kind, subject, scope)
    signature = private_key.sign(approval_signed_payload(unsigned))
    return replace(unsigned, signature_b64=base64.b64encode(signature).decode("ascii"))


def test_signed_approval_receipt_is_durable_and_scope_bound(tmp_path) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    receipt = _signed_approval(private_key, kind="DATA_SOURCE_ENROLLMENT",
                               subject="NSE:bhavcopy_cm", scope="a" * 64)
    path = tmp_path / "approvals.sqlite3"
    store = ApprovalReceiptStore(path, trusted_actor_keys={"owner-42": public_key})
    digest = store.append(receipt, now=NOW)
    assert len(digest) == 64
    store.close()

    reopened = ApprovalReceiptStore(path, trusted_actor_keys={"owner-42": public_key})
    assert reopened.find(kind=receipt.kind, subject=receipt.subject,
                         scope_sha256=receipt.scope_sha256, now=NOW) == receipt
    assert reopened.find(kind=receipt.kind, subject=receipt.subject,
                         scope_sha256="b" * 64, now=NOW) is None
    assert reopened.find(kind=receipt.kind, subject=receipt.subject,
                         scope_sha256=receipt.scope_sha256,
                         now=receipt.expires_at_utc) is None
    reopened.close()


def test_signed_approval_receipt_fails_closed_for_untrusted_or_tampered_data(tmp_path) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private_key = Ed25519PrivateKey.generate()
    other_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    other_public = other_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    receipt = _signed_approval(private_key, kind="CAPITAL", subject="strategy-1",
                               scope="c" * 64)
    path = tmp_path / "approvals.sqlite3"

    untrusted = ApprovalReceiptStore(path, trusted_actor_keys={"owner-42": other_public})
    with pytest.raises(ApprovalError, match="signature is invalid"):
        untrusted.append(receipt, now=NOW)
    untrusted.close()

    store = ApprovalReceiptStore(path, trusted_actor_keys={"owner-42": public_key})
    with pytest.raises(ApprovalError, match="unsigned"):
        store.append(replace(receipt, signature_b64=None), now=NOW)
    store.append(receipt, now=NOW)
    store._con.execute("DROP TRIGGER approval_receipts_no_update")
    store._con.execute("UPDATE approval_receipts SET body_json='{}'")
    with pytest.raises(ApprovalError, match="chain is broken|hash is invalid"):
        store.find(kind=receipt.kind, subject=receipt.subject,
                   scope_sha256=receipt.scope_sha256, now=NOW)
    store.close()
