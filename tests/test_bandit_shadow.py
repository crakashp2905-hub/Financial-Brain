from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.learning.bandit_shadow import (
    BanditShadowError,
    FrozenShadowStep,
    ShadowArmOutcome,
    evaluate_frozen_shadow,
)
from financial_brain.learning.trajectory import TransitionEvidence


START = datetime(2026, 1, 1, tzinfo=timezone.utc)
POLICY_SHA = "a" * 64
COST_SHA = "b" * 64


def outcome(arm, gross=0.0, costs=0.0):
    return ShadowArmOutcome(arm, gross, costs, True, "c" * 64)


def step(sequence, decided_days, matured_days, *, action, a, b):
    decided = START + timedelta(days=decided_days)
    return FrozenShadowStep(
        sequence=sequence, decision_id=f"d{sequence}", session_id=f"session-{sequence}",
        decided_at=decided, matured_at=START + timedelta(days=matured_days),
        eligible_arms=("CASH", "A", "B"), frozen_action=action,
        policy_receipt_sha256=f"{sequence:x}" * 64, cost_schedule_sha256=COST_SHA,
        evidence=TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
        outcomes=(outcome("CASH"), outcome("A", *a), outcome("B", *b)),
    )


def test_frozen_shadow_replay_is_deterministic_and_compares_three_net_controls():
    steps = (
        step(1, 0, 2, action="A", a=(100, 20), b=(40, 10)),
        step(2, 1, 4, action="B", a=(-20, 5), b=(50, 10)),
        step(3, 3, 4, action="A", a=(30, 10), b=(0, 0)),
    )
    report = evaluate_frozen_shadow(
        steps, policy_id="frozen-policy-v1", policy_sha256=POLICY_SHA,
        cost_schedule_sha256=COST_SHA,
    )
    replay = evaluate_frozen_shadow(
        steps, policy_id="frozen-policy-v1", policy_sha256=POLICY_SHA,
        cost_schedule_sha256=COST_SHA,
    )
    assert report.report_sha256 == replay.report_sha256
    assert report.decisions[0].policy_net_return_bps == 80
    assert report.decisions[0].equal_weight_net_return_bps == 55
    assert report.decisions[0].best_past_arm == "CASH"
    # The first reward is not mature at decision two, so it cannot drive that choice.
    assert report.decisions[1].best_past_arm == "CASH"
    # At decision three, only the first step has matured; A was the best past arm.
    assert report.decisions[2].best_past_arm == "A"
    assert report.decisions[2].best_past_net_return_bps == 20
    assert report.policy_cumulative_net_bps == 140
    assert report.equal_weight_cumulative_net_bps == pytest.approx(72.5)
    assert report.best_past_cumulative_net_bps == 20


def test_shadow_replay_rejects_nonprospective_or_unquoted_outcomes():
    rows = list(step(1, 0, 2, action="A", a=(10, 1), b=(5, 1)).outcomes)
    rows[1] = ShadowArmOutcome("A", 10, 1, False, "c" * 64)
    with pytest.raises(BanditShadowError, match="quote-backed"):
        FrozenShadowStep(
            sequence=1, decision_id="d1", session_id="s1", decided_at=START,
            matured_at=START + timedelta(days=1), eligible_arms=("CASH", "A", "B"),
            frozen_action="A", policy_receipt_sha256="1" * 64,
            cost_schedule_sha256=COST_SHA,
            evidence=TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
            outcomes=(rows[0], rows[1], rows[2]),
        )


def test_shadow_replay_rejects_historical_replay_evidence():
    valid = step(1, 0, 2, action="A", a=(10, 1), b=(5, 1))
    with pytest.raises(BanditShadowError, match="prospective"):
        FrozenShadowStep(
            sequence=1, decision_id="historical", session_id="s1", decided_at=START,
            matured_at=START + timedelta(days=1), eligible_arms=valid.eligible_arms,
            frozen_action="A", policy_receipt_sha256="1" * 64,
            cost_schedule_sha256=COST_SHA, evidence=TransitionEvidence.HISTORICAL_REPLAY,
            outcomes=valid.outcomes,
        )


def test_shadow_replay_rejects_cost_schedule_mixing_and_missing_arm_outcomes():
    base = step(1, 0, 2, action="A", a=(10, 1), b=(5, 1))
    with pytest.raises(BanditShadowError, match="every eligible arm"):
        FrozenShadowStep(
            sequence=1, decision_id="missing", session_id="s", decided_at=START,
            matured_at=START + timedelta(days=1), eligible_arms=("CASH", "A", "B"),
            frozen_action="A", policy_receipt_sha256="1" * 64,
            cost_schedule_sha256=COST_SHA, evidence=TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
            outcomes=(base.outcomes[0], base.outcomes[1]),
        )
    mixed = FrozenShadowStep(
        sequence=2, decision_id="d2", session_id="s2",
        decided_at=START + timedelta(days=3), matured_at=START + timedelta(days=4),
        eligible_arms=("CASH", "A", "B"), frozen_action="A",
        policy_receipt_sha256="2" * 64, cost_schedule_sha256="d" * 64,
        evidence=TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION, outcomes=base.outcomes,
    )
    with pytest.raises(BanditShadowError, match="frozen cost schedule"):
        evaluate_frozen_shadow((base, mixed), policy_id="p", policy_sha256=POLICY_SHA,
                               cost_schedule_sha256=COST_SHA)
