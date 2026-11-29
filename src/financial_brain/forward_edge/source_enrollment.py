"""Exact-scope human authorization for onboarding external data sources.

This module is an enrollment policy boundary. It does not grant redistribution rights or
replace the provider-specific license and retention review recorded in the scope.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .approvals import Approval, ApprovalError, approval_scope_sha256, validate_approval


class SourceEnrollmentError(PermissionError):
    """A data source was not reviewed for the exact proposed use."""


@dataclass(frozen=True)
class SourceEnrollment:
    provider_id: str
    dataset: str
    product: str
    license_basis: str
    permitted_use: str
    storage_policy: str
    redistribution_policy: str
    approval_actor_id: str
    approval_scope_sha256: str
    approved_at_utc: datetime


def source_enrollment_scope_sha256(*, provider_id: str, dataset: str, product: str,
                                   license_basis: str, permitted_use: str,
                                   storage_policy: str, redistribution_policy: str) -> str:
    """Hash provider identity and material licensing, usage, retention and redistribution terms."""
    values = (provider_id, dataset, product, license_basis, permitted_use,
              storage_policy, redistribution_policy)
    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise SourceEnrollmentError("all source identity and policy fields must be explicit")
    return approval_scope_sha256({
        "provider_id": provider_id.strip(), "dataset": dataset.strip(), "product": product.strip(),
        "license_basis": license_basis.strip(), "permitted_use": permitted_use.strip(),
        "storage_policy": storage_policy.strip(), "redistribution_policy": redistribution_policy.strip(),
        "policy_version": "DATA_SOURCE_ENROLLMENT_V1",
    })


def authorize_source_enrollment(*, provider_id: str, dataset: str, product: str,
                                license_basis: str, permitted_use: str, storage_policy: str,
                                redistribution_policy: str, approval: Approval | None,
                                now: datetime) -> SourceEnrollment:
    """Create a source enrollment receipt only after a valid human approves its exact scope."""
    scope = source_enrollment_scope_sha256(
        provider_id=provider_id, dataset=dataset, product=product, license_basis=license_basis,
        permitted_use=permitted_use, storage_policy=storage_policy,
        redistribution_policy=redistribution_policy,
    )
    subject = f"{provider_id.strip()}:{dataset.strip()}"
    if approval is None:
        raise SourceEnrollmentError("human DATA_SOURCE_ENROLLMENT approval required")
    try:
        validate_approval(approval, kind="DATA_SOURCE_ENROLLMENT", subject=subject,
                          scope_sha256=scope, now=now)
    except ApprovalError as exc:
        raise SourceEnrollmentError(f"source enrollment rejected: {exc}") from exc
    return SourceEnrollment(
        provider_id=provider_id.strip(), dataset=dataset.strip(), product=product.strip(),
        license_basis=license_basis.strip(), permitted_use=permitted_use.strip(),
        storage_policy=storage_policy.strip(), redistribution_policy=redistribution_policy.strip(),
        approval_actor_id=approval.actor_id.strip(), approval_scope_sha256=scope,
        approved_at_utc=approval.approved_at_utc,
    )
