from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Mapping

import pytest

from financial_brain.learning.options_bandit import (
    NO_TRADE, ContextualOptionBandit, OptionBanditArm, OptionBanditConfig, OptionBanditError,
)
from financial_brain.learning.delayed_feedback import DelayedFeedbackQueue
from financial_brain.learning.delayed_feedback import UnknownOutcomeReason
from financial_brain.learning.trajectory import TransitionEvidence


NOW = datetime(2026, 11, 20, 9, 30, tzinfo=timezone.utc)
QUOTE_SHA = "a" * 64
OUTCOME_SHA = "b" * 64
FEATURE_SCHEMA_SHA = "c" * 64
REWARD_DEFINITION_SHA = "d" * 64
COST_SCHEDULE_SHA = "e" * 64


def config(*, epsilon: float = 0.0) -> OptionBanditConfig:
    return OptionBanditConfig(feature_count=2, feature_schema_sha256=FEATURE_SCHEMA_SHA,
                              reward_definition_sha256=REWARD_DEFINITION_SHA,
                              cost_schedule_sha256=COST_SCHEDULE_SHA,
                              min_matured_outcomes=2, epsilon=epsilon, edge_hurdle_bps=0.0,
                              max_loss_inr=10_000, max_stress_loss_inr=8_000,
                              risk_penalty_bps_at_budget=10)


def arm(*, action="NIFTY-CE-26000", horizon=1, features=(1.0, 0.5),
        forecast=500.0, bid=100.0, ask=100.2, loss=2_000.0, tail=3_000.0,
        observed=NOW, available=NOW) -> OptionBanditArm:
    return OptionBanditArm(action, action + "-CONTRACT", "NIFTY", "CE", horizon,
                           tuple(features), forecast, REWARD_DEFINITION_SHA, bid, ask, 100, 100, 25, 1,
                           loss, tail, observed, available, QUOTE_SHA)


def seed(bandit: ContextualOptionBandit, *, decision_id: str, candidate: OptionBanditArm,
         reward: float = 100.0, behavior: Mapping[str, float] | None = None) -> None:
    bandit.seed_from_baseline(
        decision_id=decision_id, baseline_policy_id="frozen-option-baseline-v1", arm=candidate,
        decision_at=NOW, behavior_probabilities=(behavior or {candidate.action_id: 0.5, NO_TRADE: 0.5}),
        net_reward_bps=reward, matured_at=NOW + timedelta(days=1),
        elapsed_sessions=candidate.horizon_sessions,
        evidence=TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION, quote_backed=True,
        source_event_sha256=OUTCOME_SHA,
    )


def test_cold_horizon_abstains_and_models_do_not_cross_horizons() -> None:
    bandit = ContextualOptionBandit(config())
    candidate = arm()
    decision = bandit.decide(decision_id="cold", horizon_sessions=1, decision_at=NOW,
                             candidates=(candidate,))
    assert decision.action == NO_TRADE
    assert decision.action_support == (NO_TRADE,)
    assert decision.behavior_probabilities == {NO_TRADE: 1.0}
    assert decision.rejected_candidates[candidate.action_id].endswith("prospective outcome warm-up")
    assert bandit.summary()["durable"] is False
    assert bandit.summary()["promotion_authorized"] is False

    seed(bandit, decision_id="seed-1", candidate=candidate)
    seed(bandit, decision_id="seed-2", candidate=candidate)
    other = bandit.decide(decision_id="other-horizon", horizon_sessions=2, decision_at=NOW,
                          candidates=(arm(horizon=2),))
    assert other.action == NO_TRADE
    assert other.horizon_outcome_count == 0


def test_policy_selects_only_risk_and_edge_eligible_option_with_logged_propensity() -> None:
    bandit = ContextualOptionBandit(config(epsilon=0.1))
    candidate = arm()
    seed(bandit, decision_id="seed-1", candidate=candidate)
    seed(bandit, decision_id="seed-2", candidate=candidate)
    decision = bandit.decide(decision_id="selection", horizon_sessions=1,
                             decision_at=NOW + timedelta(seconds=1), candidates=(candidate,))
    assert decision.action == candidate.action_id
    assert set(decision.action_support) == {NO_TRADE, candidate.action_id}
    assert decision.behavior_probabilities[candidate.action_id] == pytest.approx(0.95)
    assert decision.behavior_probabilities[NO_TRADE] == pytest.approx(0.05)
    assert sum(decision.behavior_probabilities.values()) == pytest.approx(1.0)
    assert len(decision.candidate_snapshot_sha256[candidate.action_id]) == 64
    assert len(decision.receipt_sha256) == 64


@pytest.mark.parametrize("candidate", [
    arm(ask=110.0),
    arm(loss=10_001.0),
    arm(tail=8_001.0),
    arm(ask=100.2, bid=0.1),
    arm(observed=NOW + timedelta(seconds=1)),
])
def test_candidate_hard_limits_fail_closed_after_warmup(candidate: OptionBanditArm) -> None:
    bandit = ContextualOptionBandit(config())
    seed(bandit, decision_id="seed-1", candidate=arm())
    seed(bandit, decision_id="seed-2", candidate=arm())
    decision = bandit.decide(decision_id="screen", horizon_sessions=1,
                             decision_at=NOW + timedelta(seconds=1), candidates=(candidate,))
    assert decision.action == NO_TRADE
    assert decision.action_support == (NO_TRADE,)
    assert candidate.action_id in decision.rejected_candidates


def test_outcome_update_requires_selected_action_exact_horizon_and_forward_quote_evidence() -> None:
    bandit = ContextualOptionBandit(config())
    candidate = arm()
    seed(bandit, decision_id="seed-1", candidate=candidate)
    seed(bandit, decision_id="seed-2", candidate=candidate)
    decision = bandit.decide(decision_id="selected", horizon_sessions=1,
                             decision_at=NOW + timedelta(seconds=1), candidates=(candidate,))
    assert decision.action == candidate.action_id
    bandit.observe_outcome(decision_id=decision.decision_id, action=decision.action,
                           net_reward_bps=25.0, matured_at=NOW + timedelta(days=2), elapsed_sessions=1,
                           evidence=TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
                           quote_backed=True, source_event_sha256=OUTCOME_SHA)
    assert bandit._models[1].outcome_count == 3
    with pytest.raises(OptionBanditError, match="already been applied"):
        bandit.observe_outcome(decision_id=decision.decision_id, action=decision.action,
                               net_reward_bps=25.0, matured_at=NOW + timedelta(days=2),
                               elapsed_sessions=1,
                               evidence=TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
                               quote_backed=True, source_event_sha256=OUTCOME_SHA)


def test_replay_outcomes_cannot_warm_or_update_option_policy() -> None:
    bandit = ContextualOptionBandit(config())
    with pytest.raises(OptionBanditError, match="prospective quote-backed"):
        bandit.seed_from_baseline(
            decision_id="replay", baseline_policy_id="baseline", arm=arm(), decision_at=NOW,
            behavior_probabilities={"NIFTY-CE-26000": 0.5, NO_TRADE: 0.5}, net_reward_bps=100,
            matured_at=NOW + timedelta(days=1), elapsed_sessions=1,
            evidence=TransitionEvidence.HISTORICAL_REPLAY, quote_backed=True,
            source_event_sha256=OUTCOME_SHA,
        )


def test_extreme_baseline_reward_is_rejected_before_model_mutation() -> None:
    bandit = ContextualOptionBandit(config())
    with pytest.raises(OptionBanditError, match="reward are invalid"):
        bandit.seed_from_baseline(
            decision_id="extreme", baseline_policy_id="baseline", arm=arm(), decision_at=NOW,
            behavior_probabilities={"NIFTY-CE-26000": 0.5, NO_TRADE: 0.5}, net_reward_bps=1e9,
            matured_at=NOW + timedelta(days=1), elapsed_sessions=1,
            evidence=TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION, quote_backed=True,
            source_event_sha256=OUTCOME_SHA,
        )
    assert 1 not in bandit._models


def test_logged_policy_evaluation_refuses_unattested_behavior_propensity_logs() -> None:
    bandit = ContextualOptionBandit(config())
    candidate = arm()
    for key in ("one", "two"):
        seed(bandit, decision_id=key, candidate=candidate,
             behavior={candidate.action_id: 1.0, NO_TRADE: 0.0})
    report = bandit.evaluate_policy(
        variant_id="tries-no-trade",
        target_probabilities={key: {candidate.action_id: 0.0, NO_TRADE: 1.0}
                              for key in ("one", "two")},
    )
    assert report["status"] == "NO_VALID_OPE"
    assert report["reason"] == "BEHAVIOR_PROPENSITY_RECEIPT_MISSING"
    assert report["promotion_authorized"] is False


def test_candidate_receipt_binds_feature_and_quote_snapshot() -> None:
    bandit = ContextualOptionBandit(config(epsilon=0.1))
    candidate = arm()
    seed(bandit, decision_id="seed-1", candidate=candidate)
    seed(bandit, decision_id="seed-2", candidate=candidate)
    first = bandit.decide(decision_id="one", horizon_sessions=1,
                          decision_at=NOW + timedelta(seconds=1), candidates=(candidate,))
    changed = arm(features=(0.9, 0.5))
    second = bandit.decide(decision_id="two", horizon_sessions=1,
                           decision_at=NOW + timedelta(seconds=1), candidates=(changed,))
    assert first.candidate_snapshot_sha256[candidate.action_id] != \
        second.candidate_snapshot_sha256[changed.action_id]
    assert first.receipt_sha256 != second.receipt_sha256


def test_option_bandit_persists_decisions_and_mature_rewards_in_delayed_queue(tmp_path: Path) -> None:
    queue = DelayedFeedbackQueue(tmp_path / "option-feedback.sqlite")
    bandit = ContextualOptionBandit(config(), feedback_queue=queue)
    candidate = arm()
    seed(bandit, decision_id="baseline-one", candidate=candidate)
    seed(bandit, decision_id="baseline-two", candidate=candidate)
    assert queue.pending_count() == 0
    baseline_score = queue.score(candidate.action_id)
    assert baseline_score is not None and baseline_score.settled_count == 2

    decision_time = NOW + timedelta(days=2)
    fresh_candidate = arm(observed=decision_time, available=decision_time)
    decision = bandit.decide(
        decision_id="durable-selection", horizon_sessions=1,
        decision_at=decision_time, candidates=(fresh_candidate,),
    )
    assert decision.action == candidate.action_id
    assert queue.pending_count() == 1
    assert queue.score(candidate.action_id).settled_count == 2

    bandit.observe_outcome(
        decision_id=decision.decision_id, action=decision.action,
        net_reward_bps=25.0, matured_at=decision_time + timedelta(days=1),
        elapsed_sessions=1, evidence=TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
        quote_backed=True, source_event_sha256=OUTCOME_SHA,
    )
    score = queue.score(candidate.action_id)
    assert score is not None and score.settled_count == 3
    assert score.cumulative_reward_bps == 225
    assert queue.pending_count() == 0
    assert queue.verify() is True
    queue.close()


def test_durable_maturity_gate_rejects_early_option_outcome_before_model_mutation(
    tmp_path: Path,
) -> None:
    queue = DelayedFeedbackQueue(tmp_path / "early-feedback.sqlite")
    bandit = ContextualOptionBandit(config(), feedback_queue=queue)
    candidate = arm()
    seed(bandit, decision_id="baseline-one", candidate=candidate)
    seed(bandit, decision_id="baseline-two", candidate=candidate)
    decision_time = NOW + timedelta(days=2)
    decision = bandit.decide(
        decision_id="early-selection", horizon_sessions=1, decision_at=decision_time,
        candidates=(arm(observed=decision_time, available=decision_time),),
    )
    before = queue.score(candidate.action_id)
    assert before is not None and before.settled_count == 2
    with pytest.raises(OptionBanditError, match="durable maturity gate"):
        bandit.observe_outcome(
            decision_id=decision.decision_id, action=decision.action, net_reward_bps=25.0,
            matured_at=decision_time + timedelta(milliseconds=500), elapsed_sessions=1,
            evidence=TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION, quote_backed=True,
            source_event_sha256=OUTCOME_SHA,
        )
    after = queue.score(candidate.action_id)
    assert after == before
    assert decision.decision_id not in bandit._observed
    assert queue.pending_count() == 1
    queue.close()


def test_option_bandit_marks_missing_feedback_unknown_without_training(tmp_path: Path) -> None:
    queue = DelayedFeedbackQueue(tmp_path / "unknown-feedback.sqlite")
    bandit = ContextualOptionBandit(config(), feedback_queue=queue)
    candidate = arm()
    seed(bandit, decision_id="baseline-one", candidate=candidate)
    seed(bandit, decision_id="baseline-two", candidate=candidate)
    decision_time = NOW + timedelta(days=2)
    decision = bandit.decide(
        decision_id="censored-selection", horizon_sessions=1, decision_at=decision_time,
        candidates=(arm(observed=decision_time, available=decision_time),),
    )
    before = bandit.summary()["horizons"]["1"]["model_sha256"]
    bandit.observe_unknown(
        decision_id=decision.decision_id, action=decision.action,
        reason=UnknownOutcomeReason.CENSORED, observed_at=decision_time + timedelta(days=1),
        source_event_sha256=OUTCOME_SHA,
    )
    after = bandit.summary()["horizons"]["1"]["model_sha256"]
    assert before == after
    assert bandit.summary()["unknown_option_outcome_count"] == 1
    assert queue.pending_count() == 0
    assert queue.unknown_count() == 1
    assert queue.score(candidate.action_id).settled_count == 2
    assert queue.verify() is True
    queue.close()
