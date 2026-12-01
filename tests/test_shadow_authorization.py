from datetime import date, datetime, timedelta, timezone

import pytest

from financial_brain.forward_edge.data_permissions import (
    DataPermission,
    DataUse,
    PermissionStatus,
)
from financial_brain.learning.bandit_arms import ArmEligibility, BanditArmRegistry, CORE_ARM_IDS
from financial_brain.learning.shadow_authorization import (
    ShadowAuthorizationError,
    ShadowExplorationAuthorization,
    select_authorized_shadow_observation,
)


NOW = datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc)


def registry(*eligible):
    return BanditArmRegistry(tuple(ArmEligibility(
        arm_id, arm_id == "CASH" or arm_id in eligible,
        "CASH_ALWAYS_AVAILABLE" if arm_id == "CASH" else
        "ELIGIBLE" if arm_id in eligible else "NOT_ELIGIBLE",
        None if arm_id == "CASH" else "a" * 64 if arm_id in eligible else None,
    ) for arm_id in CORE_ARM_IDS))


def permissions(*uses):
    return tuple(DataPermission(
        "KITE_READ_ONLY", use, PermissionStatus.USE_ALLOWED, date(2026, 1, 1),
        date(2026, 12, 31), f"review://kite/{use.value}", "reviewer-1",
    ) for use in uses)


def authorization(*, data_permissions=None, allowed=("H005", "H003", "P3"), **changes):
    values = {
        "experiment_id": "shadow-exp-1", "account_scope_id": "PAPER:shadow-portfolio-1",
        "allowed_arm_ids": tuple(allowed), "source_ids": ("KITE_READ_ONLY",),
        "data_permissions": (permissions(DataUse.PAPER_SIMULATION,
                                           DataUse.PROSPECTIVE_PAPER_CAPTURE)
                             if data_permissions is None else data_permissions),
        "reviewed_at": NOW - timedelta(days=1), "effective_through": date(2026, 12, 31),
        "reviewer": "reviewer-1", "approval_evidence_ref": "approval://shadow-exp-1",
        "exploration_rationale": "Measure strategy candidates in paper observation only.",
        "expected_observation_count": 100, "policy_sha256": "b" * 64,
    }
    values.update(changes)
    return ShadowExplorationAuthorization(**values)


def select(auth):
    return select_authorized_shadow_observation(
        decision_id="d1", decision_at=NOW, registry=registry("H005", "H003"),
        score_bps={"H005": 5.0, "H003": 4.0}, epsilon=0.5,
        seed="frozen-seed", authorization=auth,
    )


def test_authorized_shadow_emits_only_passive_candidate_with_permission_receipts():
    result = select(authorization())
    assert result.account_scope_id == "PAPER:shadow-portfolio-1"
    assert result.observation_candidate_arm in {"H005", "H003"}
    assert dict(result.behavior_probabilities) == {"H005": 0.75, "H003": 0.25}
    assert result.observation_only is True
    assert result.physical_execution_authorized is False
    assert len(result.source_permission_refs) == 2
    assert result.authorization_sha256 != result.policy_decision_sha256


def test_missing_or_unknown_data_use_permission_fails_closed():
    with pytest.raises(ShadowAuthorizationError, match="missing effective data-use"):
        select(authorization(data_permissions=permissions(DataUse.PAPER_SIMULATION)))
    unknown = DataPermission(
        "KITE_READ_ONLY", DataUse.PROSPECTIVE_PAPER_CAPTURE,
        PermissionStatus.UNKNOWN_RIGHTS, None, None, "rights://unknown", None,
    )
    with pytest.raises(ShadowAuthorizationError, match="missing effective data-use"):
        select(authorization(data_permissions=permissions(DataUse.PAPER_SIMULATION,)
                                          + (unknown,)))


def test_expired_approval_and_out_of_scope_arms_fail_closed():
    with pytest.raises(ShadowAuthorizationError, match="not reviewed or effective"):
        select(authorization(effective_through=date(2026, 11, 29)))
    with pytest.raises(ShadowAuthorizationError, match="outside the reviewed shadow scope"):
        select(authorization(allowed=("H005",)))


def test_approval_cannot_postdate_observation():
    with pytest.raises(ShadowAuthorizationError, match="not reviewed or effective"):
        select(authorization(reviewed_at=NOW + timedelta(seconds=1)))
