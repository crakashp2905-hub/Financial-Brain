"""Research-only contextual bandit for parent-order execution choices.

The policy chooses among caller-declared and explicitly supported execution actions. It
does not simulate queue priority or manufacture fills: matured reward is calculated from
reported fills with :mod:`execution_reward`, including deadline and residual-quantity
penalties. Decisions are in-memory receipts; no paper-runner integration or promotion
authority is provided.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Mapping

import numpy as np

from .execution_reward import ExecutionFill, ParentOrder, score_execution
from .trajectory import TransitionEvidence

NO_TRADE = "NO_EXECUTION_ACTION"
_HEX = set("0123456789abcdef")


class ExecutionBanditError(ValueError):
    """Invalid action, chronology, support or fill evidence."""


def _utc(value: datetime, label: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ExecutionBanditError(f"{label} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _sha(value: str, label: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(c not in _HEX for c in value):
        raise ExecutionBanditError(f"{label} must be lowercase SHA-256")
    return value


@dataclass(frozen=True, slots=True)
class ExecutionAction:
    """One execution policy arm; support must be established by the caller."""

    action_id: str
    features: tuple[float, ...]
    supported: bool
    support_reason: str

    def __post_init__(self) -> None:
        if not self.action_id.strip() or self.action_id == NO_TRADE:
            raise ExecutionBanditError("action must have a distinct non-empty ID")
        if type(self.supported) is not bool or not self.support_reason.strip():
            raise ExecutionBanditError("every action requires an explicit support decision and reason")


@dataclass(frozen=True, slots=True)
class ExecutionBanditConfig:
    feature_count: int
    feature_schema_sha256: str
    reward_definition_sha256: str
    cost_schedule_sha256: str
    min_matured_outcomes: int = 30
    ridge_lambda: float = 1.0
    epsilon: float = 0.05
    max_inverse_propensity_weight: float = 10.0
    max_abs_reward_inr: float = 10_000_000.0
    max_quote_age_seconds: float = 5.0
    seed: str = "execution-contextual-bandit-v1"

    def __post_init__(self) -> None:
        if type(self.feature_count) is not int or self.feature_count <= 0:
            raise ExecutionBanditError("feature_count must be a positive integer")
        if type(self.min_matured_outcomes) is not int or self.min_matured_outcomes < 2:
            raise ExecutionBanditError("minimum outcomes must be at least two")
        for value, name in ((self.feature_schema_sha256, "feature_schema_sha256"),
                            (self.reward_definition_sha256, "reward_definition_sha256"),
                            (self.cost_schedule_sha256, "cost_schedule_sha256")):
            _sha(value, name)
        if any(not math.isfinite(x) or x <= 0 for x in (
            self.ridge_lambda, self.max_inverse_propensity_weight,
            self.max_abs_reward_inr, self.max_quote_age_seconds,
        )):
            raise ExecutionBanditError("ridge and configured bounds must be finite and positive")
        if not math.isfinite(self.epsilon) or not 0 <= self.epsilon <= 1 or not self.seed.strip():
            raise ExecutionBanditError("epsilon or seed is invalid")

    def digest(self) -> str:
        value = {key: getattr(self, key) for key in self.__dataclass_fields__}
        raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(raw.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ExecutionDecision:
    decision_id: str
    decided_at: datetime
    action: str
    action_support: tuple[str, ...]
    behavior_probabilities: Mapping[str, float]
    scores_inr: Mapping[str, float]
    model_outcome_count: int
    context_sha256: str
    receipt_sha256: str


@dataclass(slots=True)
class _Model:
    matrix: np.ndarray
    target: np.ndarray
    count: int = 0


class ContextualExecutionBandit:
    """Ridge contextual policy with explicit behavior support and fill-based rewards.

    Cold start selects the no-trade/execution-abstention action. Training observations
    require prospectively observed or independently attested evidence; replay evidence may
    be scored outside this learner but cannot train it. A caller supplies the frozen
    action set and support assessment at every decision.
    """

    def __init__(self, config: ExecutionBanditConfig) -> None:
        self.config = config
        self._models: dict[str, _Model] = {}
        self._decisions: dict[str, tuple[ExecutionDecision, dict[str, tuple[float, ...]]]] = {}
        self._observed: set[str] = set()

    def decide(self, *, decision_id: str, decision_at: datetime,
               quote_observed_at: datetime,
               quote_available_at: datetime, quote_event_sha256: str,
               no_execution_penalty_inr: float,
               actions: tuple[ExecutionAction, ...]) -> ExecutionDecision:
        if not decision_id.strip() or decision_id in self._decisions:
            raise ExecutionBanditError("decision ID must be non-empty and unique")
        decided = _utc(decision_at, "decision_at")
        observed, available = _utc(quote_observed_at, "quote_observed_at"), _utc(
            quote_available_at, "quote_available_at")
        if observed > available or available > decided or (
            decided - observed).total_seconds() > self.config.max_quote_age_seconds:
            raise ExecutionBanditError("quote must be fresh and available by the decision time")
        quote_hash = _sha(quote_event_sha256, "quote_event_sha256")
        if not math.isfinite(no_execution_penalty_inr) or no_execution_penalty_inr <= 0:
            raise ExecutionBanditError("positive cost of missing the approved parent is required")
        if len({a.action_id for a in actions}) != len(actions):
            raise ExecutionBanditError("action IDs must be unique")
        for arm in actions:
            if len(arm.features) != self.config.feature_count or any(
                isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                or abs(v) > 1_000_000 for v in arm.features
            ):
                raise ExecutionBanditError("each arm feature vector must match the frozen finite schema")
        supported = tuple(sorted(a.action_id for a in actions if a.supported))
        # Negative costs are rewards; missing the approved parent has an explicit
        # alpha-decay penalty, so abstention cannot masquerade as free execution.
        scores = {NO_TRADE: -no_execution_penalty_inr}
        contexts = {a.action_id: tuple(float(v) for v in (1.0, *a.features)) for a in actions}
        counts = {action: self._models[action].count if action in self._models else 0
                  for action in supported}
        for action_id in supported:
            model = self._models.get(action_id)
            if model is not None and model.count >= self.config.min_matured_outcomes:
                x = np.asarray(contexts[action_id])
                estimate = -float(x @ np.linalg.solve(model.matrix, model.target))
                if not math.isfinite(estimate):
                    raise ExecutionBanditError("model reward estimate is non-finite")
                scores[action_id] = estimate
            else:
                # Keep supported cold arms in logged randomized exploration support.
                scores[action_id] = -no_execution_penalty_inr / 2.0
        support = tuple(sorted(scores))
        best = max(support, key=lambda a: (scores[a], a == NO_TRADE, a))
        epsilon = self.config.epsilon if len(support) > 1 else 0.0
        probabilities = {action: epsilon / len(support) for action in support}
        probabilities[best] += 1.0 - epsilon
        digest = hashlib.sha256(json.dumps({
            "decision_id": decision_id, "decided_at": decided.isoformat(),
            "quote_sha256": quote_hash, "no_execution_penalty_inr": no_execution_penalty_inr,
            "actions": [(a.action_id, a.features, a.supported, a.support_reason) for a in actions],
        }, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        body = {"decision_id": decision_id, "decided_at": decided.isoformat(), "action": best,
                "support": support, "probabilities": probabilities, "scores": scores,
                "counts": counts, "context_sha256": digest, "config_sha256": self.config.digest()}
        receipt_hash = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                              allow_nan=False).encode()).hexdigest()
        receipt = ExecutionDecision(decision_id, decided, best, support,
                                    MappingProxyType(probabilities), MappingProxyType(scores),
                                    counts.get(best, 0), digest, receipt_hash)
        self._decisions[decision_id] = (receipt, {best: contexts[best]} if best != NO_TRADE else {})
        return receipt

    def observe_fills(self, *, decision_id: str, action: str, parent: ParentOrder,
                      fills: tuple[ExecutionFill, ...], matured_at: datetime,
                      evidence: TransitionEvidence, source_event_sha256: str) -> dict[str, object]:
        if decision_id not in self._decisions:
            raise ExecutionBanditError("unknown decision")
        if decision_id in self._observed:
            raise ExecutionBanditError("decision outcome has already been applied")
        decision, contexts = self._decisions[decision_id]
        if action != decision.action or action == NO_TRADE or action not in contexts:
            raise ExecutionBanditError("only the selected supported action may update the model")
        if evidence not in {TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
                            TransitionEvidence.INDEPENDENTLY_ATTESTED_FORWARD}:
            raise ExecutionBanditError("replay and fixture outcomes cannot train the policy")
        _utc(matured_at, "matured_at")
        if _utc(matured_at, "matured_at") < _utc(parent.deadline, "parent deadline"):
            raise ExecutionBanditError("execution outcome cannot mature before the parent deadline")
        if _utc(parent.approved_at, "approved_at") < decision.decided_at:
            raise ExecutionBanditError("approved parent must follow its decision receipt")
        _sha(source_event_sha256, "source_event_sha256")
        result = score_execution(parent, fills)
        total_cost = result["total_execution_cost_inr"]
        if not isinstance(total_cost, (int, float)):
            raise ExecutionBanditError("execution scorer did not return a numeric total cost")
        reward = -float(total_cost)
        if not math.isfinite(reward) or abs(reward) > self.config.max_abs_reward_inr:
            raise ExecutionBanditError("execution reward exceeds the frozen bound")
        vector = np.asarray(contexts[action])
        propensity = decision.behavior_probabilities[action]
        if propensity <= 0:
            raise ExecutionBanditError("selected action lacks logged behavior probability")
        weight = min(1.0 / propensity, self.config.max_inverse_propensity_weight)
        model = self._models.setdefault(action, _Model(
            np.eye(self.config.feature_count + 1) * self.config.ridge_lambda,
            np.zeros(self.config.feature_count + 1)))
        model.matrix += weight * np.outer(vector, vector)
        model.target += weight * vector * reward
        model.count += 1
        self._observed.add(decision_id)
        return {**result, "net_reward_inr": reward, "selected_action": action,
                "behavior_probability": propensity, "evidence": evidence.value,
                "model_outcome_count": model.count, "research_only": True}

    def summary(self) -> dict[str, object]:
        body = {"schema": "fb.learning.contextual-execution-bandit.v1",
                "policy_config_sha256": self.config.digest(), "decision_count": len(self._decisions),
                "matured_outcome_count": sum(model.count for model in self._models.values()),
                "per_action_outcomes": {key: model.count for key, model in sorted(self._models.items())},
                "research_only": True,
                "durable": False, "paper_runner_integrated": False,
                "promotion_authorized": False}
        return {**body, "summary_sha256": hashlib.sha256(json.dumps(
            body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()}


__all__ = ["ContextualExecutionBandit", "ExecutionAction", "ExecutionBanditConfig",
           "ExecutionDecision", "ExecutionBanditError", "NO_TRADE"]
