from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.forward_edge.approvals import Approval, approval_scope_sha256
from financial_brain.forward_edge.governance import (
    HUMAN_CONTROL_KINDS,
    GovernanceError,
    authorize_control_change,
)

NOW = datetime(2026, 11, 29, 9, tzinfo=timezone.utc)
SUBJECT = "strategy-family:intraday-breakout"
SCOPE = {"old": "v1", "new": "v2", "reason": "reviewed change"}
SCOPE_SHA = approval_scope_sha256(SCOPE)


def approval(kind, **changes):
    values = {
        "kind": kind,
        "subject": SUBJECT,
        "scope_sha256": SCOPE_SHA,
        "actor_id": "Ramesh",
        "actor_type": "human",
        "approved_at_utc": NOW - timedelta(minutes=1),
        "expires_at_utc": NOW + timedelta(hours=1),
    }
    values.update(changes)
    return Approval(**values)


@pytest.mark.parametrize("kind", sorted(HUMAN_CONTROL_KINDS))
def test_each_protected_control_change_requires_and_accepts_exact_human_approval(kind):
    authorize_control_change(kind, SUBJECT, SCOPE_SHA, approval(kind), NOW)


@pytest.mark.parametrize("kind", sorted(HUMAN_CONTROL_KINDS))
def test_each_protected_control_change_fails_without_approval(kind):
    with pytest.raises(GovernanceError, match="human approval"):
        authorize_control_change(kind, SUBJECT, SCOPE_SHA, None, NOW)


def test_agent_expired_wrong_scope_and_future_approvals_fail_closed():
    good = approval("STATISTICAL_THRESHOLD")
    with pytest.raises(GovernanceError, match="agent or non-human"):
        authorize_control_change("STATISTICAL_THRESHOLD", SUBJECT, SCOPE_SHA,
                                 approval("STATISTICAL_THRESHOLD", actor_id="agent:optimizer"), NOW)
    with pytest.raises(GovernanceError, match="expired"):
        authorize_control_change("STATISTICAL_THRESHOLD", SUBJECT, SCOPE_SHA,
                                 approval("STATISTICAL_THRESHOLD", expires_at_utc=NOW), NOW)
    with pytest.raises(GovernanceError, match="scope hash changed"):
        authorize_control_change("STATISTICAL_THRESHOLD", SUBJECT, "b" * 64, good, NOW)
    with pytest.raises(GovernanceError, match="not yet valid"):
        authorize_control_change("STATISTICAL_THRESHOLD", SUBJECT, SCOPE_SHA,
                                 approval("STATISTICAL_THRESHOLD", approved_at_utc=NOW + timedelta(seconds=1)), NOW)


def test_approval_cannot_authorize_a_different_or_unprotected_control():
    with pytest.raises(GovernanceError, match="not a protected"):
        authorize_control_change("CASH", SUBJECT, SCOPE_SHA, approval("STATISTICAL_THRESHOLD"), NOW)
    with pytest.raises(GovernanceError, match="approval is for"):
        authorize_control_change("CAPITAL_CAP", SUBJECT, SCOPE_SHA,
                                 approval("STATISTICAL_THRESHOLD"), NOW)
