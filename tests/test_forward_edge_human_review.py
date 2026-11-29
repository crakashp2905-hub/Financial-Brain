from datetime import date, datetime, timedelta, timezone

import pytest

from financial_brain.forward_edge.approvals import Approval, ApprovalError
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
