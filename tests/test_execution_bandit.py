from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.learning.execution_bandit import (
    NO_TRADE, ContextualExecutionBandit, ExecutionAction, ExecutionBanditConfig,
    ExecutionBanditError,
)
from financial_brain.learning.execution_reward import ExecutionFill, ParentOrder
from financial_brain.learning.trajectory import TransitionEvidence


NOW = datetime(2026, 11, 20, 9, 30, tzinfo=timezone.utc)
QUOTE = "a" * 64
OUTCOME = "b" * 64


def config(*, minimum: int = 2, epsilon: float = 0.0) -> ExecutionBanditConfig:
    return ExecutionBanditConfig(feature_count=2, feature_schema_sha256="c" * 64,
                                  reward_definition_sha256="d" * 64,
                                  cost_schedule_sha256="e" * 64,
                                  min_matured_outcomes=minimum, epsilon=epsilon)


def action(name: str, *, features=(1.0, 0.5), supported=True) -> ExecutionAction:
    return ExecutionAction(name, tuple(features), supported, "replay-verified action support")


def decide(policy: ContextualExecutionBandit, name="decision", actions=None):
    return policy.decide(decision_id=name, decision_at=NOW, quote_observed_at=NOW,
                         quote_available_at=NOW, quote_event_sha256=QUOTE,
                         no_execution_penalty_inr=500.0,
                         actions=tuple(actions or (action("passive"), action("marketable"))))


def parent(*, deadline=None) -> ParentOrder:
    return ParentOrder("parent-1", "BUY", 10, 100.0, NOW,
                       deadline or NOW + timedelta(minutes=2), 50.0)


def observe(policy, decision, *, fills=(), evidence=TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION):
    return policy.observe_fills(decision_id=decision.decision_id, action=decision.action,
                                parent=parent(), fills=tuple(fills), matured_at=NOW + timedelta(minutes=3),
                                evidence=evidence, source_event_sha256=OUTCOME)


def test_decision_logs_only_supported_actions_and_behavior_propensities() -> None:
    policy = ContextualExecutionBandit(config(epsilon=0.2))
    receipt = decide(policy, actions=(action("passive"), action("unsupported", supported=False)))
    assert receipt.action == "passive"
    assert receipt.action_support == (NO_TRADE, "passive")
    assert receipt.behavior_probabilities == {NO_TRADE: 0.1, "passive": 0.9}
    assert len(receipt.context_sha256) == len(receipt.receipt_sha256) == 64


def test_late_or_missing_fills_are_charged_and_update_action_model() -> None:
    policy = ContextualExecutionBandit(config())
    receipt = decide(policy)
    result = observe(policy, receipt)
    assert receipt.action != NO_TRADE
    assert result["filled_quantity"] == 0
    assert result["residual_quantity"] == 10
    assert result["alpha_decay_non_fill_penalty_inr"] == 500.0
    assert result["net_reward_inr"] == -500.0
    assert policy.summary()["per_action_outcomes"] == {receipt.action: 1}


def test_partial_fill_and_fees_enter_reward() -> None:
    policy = ContextualExecutionBandit(config())
    receipt = decide(policy)
    fill = ExecutionFill("fill-1", 4, 100.2, 2.0, NOW + timedelta(minutes=1), "SIMULATED")
    result = observe(policy, receipt, fills=(fill,))
    assert result["filled_quantity"] == 4
    assert result["implementation_shortfall_inr"] == pytest.approx(0.8)
    assert result["fees_inr"] == 2.0
    assert result["alpha_decay_non_fill_penalty_inr"] == 300.0


def test_duplicate_observation_and_replayed_training_are_rejected() -> None:
    policy = ContextualExecutionBandit(config())
    receipt = decide(policy)
    observe(policy, receipt)
    with pytest.raises(ExecutionBanditError, match="already been applied"):
        observe(policy, receipt)
    other = ContextualExecutionBandit(config())
    choice = decide(other, "replay")
    with pytest.raises(ExecutionBanditError, match="cannot train"):
        observe(other, choice, evidence=TransitionEvidence.HISTORICAL_REPLAY)


def test_stale_quote_or_missing_parent_penalty_fails_closed() -> None:
    policy = ContextualExecutionBandit(config())
    with pytest.raises(ExecutionBanditError, match="fresh"):
        policy.decide(decision_id="stale", decision_at=NOW + timedelta(seconds=6),
                      quote_observed_at=NOW, quote_available_at=NOW,
                      quote_event_sha256=QUOTE, no_execution_penalty_inr=1,
                      actions=(action("passive"),))
    with pytest.raises(ExecutionBanditError, match="missing the approved parent"):
        policy.decide(decision_id="no-penalty", decision_at=NOW, quote_observed_at=NOW,
                      quote_available_at=NOW, quote_event_sha256=QUOTE,
                      no_execution_penalty_inr=0, actions=(action("passive"),))


def test_outcome_before_execution_deadline_is_rejected() -> None:
    policy = ContextualExecutionBandit(config())
    receipt = decide(policy)
    with pytest.raises(ExecutionBanditError, match="cannot mature before"):
        policy.observe_fills(decision_id=receipt.decision_id, action=receipt.action,
                             parent=parent(), fills=(), matured_at=NOW + timedelta(seconds=30),
                             evidence=TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
                             source_event_sha256=OUTCOME)


def test_action_models_are_isolated_and_cold_actions_explore_only_with_support() -> None:
    policy = ContextualExecutionBandit(config(minimum=2, epsilon=0.2))
    first = decide(policy, "one")
    observe(policy, first, fills=(ExecutionFill("f1", 10, 99.0, 0.0,
                                               NOW + timedelta(minutes=1), "SIMULATED"),))
    second = decide(policy, "two", actions=(action("passive"), action("other", supported=False)))
    assert second.action_support == (NO_TRADE, "passive")
    assert second.behavior_probabilities["passive"] > 0
    assert second.model_outcome_count == 1


def test_policy_is_explicitly_research_only_and_not_durable() -> None:
    policy = ContextualExecutionBandit(config())
    assert policy.summary()["research_only"] is True
    assert policy.summary()["durable"] is False
    assert policy.summary()["paper_runner_integrated"] is False
    assert policy.summary()["promotion_authorized"] is False
