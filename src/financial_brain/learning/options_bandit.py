"""Research-only contextual bandit for quoted long-option contract/NO_TRADE choice.

This module is a policy component, not a paper runner or a claim of profitable selection. It uses
separate ridge models for each holding horizon, admits only fresh two-sided quote candidates that
fit explicit premium/stress-risk limits, and abstains until the horizon has enough resolved,
prospectively observed quote-backed outcomes. Sequential RL, option writing, broker orders and
fantasy midpoint fills are outside this interface.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import MappingProxyType
from typing import Mapping

import numpy as np

from .off_policy import LoggedBanditDecision, evaluate_logged_policy
from .delayed_feedback import (
    DelayedFeedbackError, DelayedFeedbackQueue, UnknownOutcomeReason,
)
from .trajectory import RewardHorizonSpec, RewardHorizonUnit, TransitionEvidence

NO_TRADE = "NO_TRADE"
_SHA256 = set("0123456789abcdef")


class OptionBanditError(ValueError):
    """Invalid action, support, risk, chronology or outcome evidence."""


def _aware(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise OptionBanditError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _sha256(value: str, name: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(char not in _SHA256 for char in value):
        raise OptionBanditError(f"{name} must be a lowercase SHA-256")
    return value


@dataclass(frozen=True, slots=True)
class OptionBanditArm:
    """One buy-only option candidate with decision-time observed quote and risk evidence."""

    action_id: str
    contract_id: str
    underlying: str
    option_right: str
    horizon_sessions: int
    features: tuple[float, ...]
    forecast_net_alpha_bps: float
    reward_definition_sha256: str
    bid: float
    ask: float
    bid_qty: int
    ask_qty: int
    lot_size: int
    proposed_lots: int
    max_loss_inr: float
    stress_loss_inr: float
    quote_observed_at: datetime
    quote_available_at: datetime
    quote_event_sha256: str

    def validate(self, *, feature_count: int, decision_at: datetime,
                 config: "OptionBanditConfig") -> None:
        if (any(not isinstance(value, str) or not value.strip() for value in
                (self.action_id, self.contract_id, self.underlying, self.option_right))
                or self.action_id == NO_TRADE or self.option_right not in {"CE", "PE"}):
            raise OptionBanditError("arm requires a distinct action, exact contract, underlying and CE/PE right")
        if type(self.horizon_sessions) is not int or self.horizon_sessions <= 0:
            raise OptionBanditError("arm horizon must be a positive integer number of sessions")
        if not isinstance(self.features, tuple) or len(self.features) != feature_count or any(
            isinstance(x, bool) or not isinstance(x, (int, float))
            or not math.isfinite(x) or abs(x) > 10_000 for x in self.features
        ):
            raise OptionBanditError("arm features must be finite and match the frozen feature dimension")
        numeric = (self.forecast_net_alpha_bps, self.bid, self.ask,
                   self.max_loss_inr, self.stress_loss_inr)
        if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x)
               for x in numeric):
            raise OptionBanditError("arm prices, alpha and risk values must be finite")
        if self.bid <= 0 or self.ask < self.bid or self.forecast_net_alpha_bps < 0:
            raise OptionBanditError("arm needs a valid two-sided quote and non-negative forecast net alpha")
        for value, name in ((self.bid_qty, "bid_qty"), (self.ask_qty, "ask_qty"),
                            (self.lot_size, "lot_size"), (self.proposed_lots, "proposed_lots")):
            if type(value) is not int or value < (1 if name in {"lot_size", "proposed_lots"} else 0):
                raise OptionBanditError(f"{name} has an invalid value")
        if self.ask_qty < self.lot_size * self.proposed_lots:
            raise OptionBanditError("visible ask depth cannot support the proposed long-option lots")
        if self.reward_definition_sha256 != config.reward_definition_sha256:
            raise OptionBanditError("candidate forecast reward basis differs from the frozen policy reward basis")
        if self.max_loss_inr <= 0 or self.stress_loss_inr < 0:
            raise OptionBanditError("premium loss must be positive and stress loss non-negative")
        if self.max_loss_inr > config.max_loss_inr or self.stress_loss_inr > config.max_stress_loss_inr:
            raise OptionBanditError("option premium or stress loss exceeds the configured per-trade limit")
        spread_bps = (self.ask - self.bid) / ((self.ask + self.bid) / 2.0) * 10_000
        if spread_bps > config.max_spread_bps:
            raise OptionBanditError("option spread exceeds the configured limit")
        decided = _aware(decision_at, "decision_at")
        observed = _aware(self.quote_observed_at, "quote_observed_at")
        available = _aware(self.quote_available_at, "quote_available_at")
        if observed > available or available > decided or decided - observed > timedelta(
            seconds=config.max_quote_age_seconds
        ):
            raise OptionBanditError("quote is unavailable, future-dated or stale at the decision time")
        _sha256(self.quote_event_sha256, "quote_event_sha256")


@dataclass(frozen=True, slots=True)
class OptionBanditConfig:
    feature_count: int
    feature_schema_sha256: str
    reward_definition_sha256: str
    cost_schedule_sha256: str
    min_matured_outcomes: int = 30
    ridge_lambda: float = 1.0
    confidence_z: float = 1.645
    assumed_reward_noise_bps: float = 100.0
    max_abs_reward_bps: float = 100_000.0
    epsilon: float = 0.05
    max_inverse_propensity_weight: float = 10.0
    edge_hurdle_bps: float = 0.0
    risk_penalty_bps_at_budget: float = 25.0
    max_loss_inr: float = 10_000.0
    max_stress_loss_inr: float = 10_000.0
    max_quote_age_seconds: float = 30.0
    max_spread_bps: float = 100.0
    seed: str = "options-contextual-bandit-v1"

    def __post_init__(self) -> None:
        if type(self.feature_count) is not int or self.feature_count <= 0:
            raise OptionBanditError("feature_count must be a positive integer")
        if type(self.min_matured_outcomes) is not int or self.min_matured_outcomes < 2:
            raise OptionBanditError("min_matured_outcomes must be at least two")
        _sha256(self.feature_schema_sha256, "feature_schema_sha256")
        _sha256(self.reward_definition_sha256, "reward_definition_sha256")
        _sha256(self.cost_schedule_sha256, "cost_schedule_sha256")
        finite_positive = (self.ridge_lambda, self.confidence_z, self.max_inverse_propensity_weight,
                           self.assumed_reward_noise_bps, self.max_abs_reward_bps,
                           self.max_loss_inr, self.max_stress_loss_inr, self.max_quote_age_seconds,
                           self.max_spread_bps)
        if any(not math.isfinite(x) or x <= 0 for x in finite_positive):
            raise OptionBanditError("ridge, uncertainty, propensity and hard-risk limits must be positive")
        if (not math.isfinite(self.epsilon) or not 0 <= self.epsilon <= 1
                or not math.isfinite(self.edge_hurdle_bps) or self.edge_hurdle_bps < 0
                or not math.isfinite(self.risk_penalty_bps_at_budget)
                or self.risk_penalty_bps_at_budget < 0 or not self.seed.strip()):
            raise OptionBanditError("epsilon, edge hurdle, risk penalty and seed are invalid")

    def digest(self) -> str:
        payload = json.dumps({name: getattr(self, name) for name in self.__dataclass_fields__},
                             sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(payload.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class OptionBanditDecision:
    decision_id: str
    horizon_sessions: int
    decided_at: datetime
    action: str
    action_support: tuple[str, ...]
    behavior_probabilities: Mapping[str, float]
    scores_bps: Mapping[str, float]
    rejected_candidates: Mapping[str, str]
    candidate_snapshot_sha256: Mapping[str, str]
    selected_quote_event_sha256: str | None
    horizon_outcome_count: int
    model_sha256: str
    receipt_sha256: str


@dataclass(slots=True)
class _HorizonModel:
    matrix: np.ndarray
    target: np.ndarray
    outcome_count: int = 0


class ContextualOptionBandit:
    """Risk-aware, horizon-specific contract/NO_TRADE contextual policy.

    The optional delayed-feedback queue persists decision and maturity evidence independently of
    this in-memory model. The model itself is not restored from that journal; callers still need
    protected model snapshots and runner recovery before deployment. This remains a research policy,
    not broker integration or permission to act on live capital.
    """

    def __init__(self, config: OptionBanditConfig, *,
                 feedback_queue: DelayedFeedbackQueue | None = None) -> None:
        self.config = config
        self.feedback_queue = feedback_queue
        dimension = config.feature_count + 1  # fixed intercept
        self._models: dict[int, _HorizonModel] = {}
        self._decisions: dict[str, tuple[OptionBanditDecision, dict[str, tuple[float, ...]]]] = {}
        self._observed: set[str] = set()
        self._unknown: set[str] = set()
        self._logged_rewards: dict[str, tuple[str, float, dict[str, float]]] = {}
        self._dimension = dimension

    def decide(self, *, decision_id: str, horizon_sessions: int, decision_at: datetime,
               candidates: tuple[OptionBanditArm, ...]) -> OptionBanditDecision:
        if not decision_id.strip() or decision_id in self._decisions:
            raise OptionBanditError("decision ID is required and must be unique")
        if type(horizon_sessions) is not int or horizon_sessions <= 0:
            raise OptionBanditError("decision horizon must be a positive integer session count")
        as_of = _aware(decision_at, "decision_at")
        if len({arm.action_id for arm in candidates}) != len(candidates):
            raise OptionBanditError("candidate action IDs must be unique")
        model = self._models.get(horizon_sessions)
        count = 0 if model is None else model.outcome_count
        scores: dict[str, float] = {NO_TRADE: 0.0}
        rejected: dict[str, str] = {}
        contexts: dict[str, tuple[float, ...]] = {}
        snapshots = {arm.action_id: _arm_sha256(arm) for arm in candidates}
        if count >= self.config.min_matured_outcomes:
            for arm in candidates:
                try:
                    arm.validate(feature_count=self.config.feature_count, decision_at=as_of,
                                 config=self.config)
                except OptionBanditError as exc:
                    rejected[arm.action_id] = str(exc)
                    continue
                if arm.horizon_sessions != horizon_sessions:
                    rejected[arm.action_id] = "candidate horizon differs from policy horizon"
                    continue
                vector = np.asarray((1.0, *arm.features), dtype=np.float64)
                assert model is not None
                mean = float(vector @ np.linalg.solve(model.matrix, model.target))
                variance = float(vector @ np.linalg.solve(model.matrix, vector))
                if not math.isfinite(mean) or not math.isfinite(variance) or variance < 0:
                    rejected[arm.action_id] = "model prediction or uncertainty is invalid"
                    continue
                lower_bound = mean - self.config.confidence_z * self.config.assumed_reward_noise_bps * math.sqrt(variance)
                risk_fraction = max(arm.max_loss_inr / self.config.max_loss_inr,
                                    arm.stress_loss_inr / self.config.max_stress_loss_inr)
                risk_penalty = self.config.risk_penalty_bps_at_budget * risk_fraction
                score = min(arm.forecast_net_alpha_bps, lower_bound) - risk_penalty
                if score <= self.config.edge_hurdle_bps:
                    rejected[arm.action_id] = "risk-adjusted lower confidence bound does not clear edge hurdle"
                    continue
                scores[arm.action_id] = score
                contexts[arm.action_id] = tuple(float(x) for x in vector)
        elif candidates:
            for arm in candidates:
                rejected[arm.action_id] = "horizon model is below its prospective outcome warm-up"

        support = tuple(sorted(scores))
        best = max(support, key=lambda action: (scores[action], action == NO_TRADE, action))
        epsilon = self.config.epsilon if len(support) > 1 else 0.0
        probabilities = {action: epsilon / len(support) for action in support}
        probabilities[best] += 1.0 - epsilon
        action = self._sample(decision_id, probabilities)
        selected_hash = next((arm.quote_event_sha256 for arm in candidates
                              if arm.action_id == action), None)
        model_hash = self._model_hash(horizon_sessions)
        body = {
            "decision_id": decision_id, "horizon_sessions": horizon_sessions,
            "decided_at": as_of.isoformat(), "action": action, "action_support": support,
            "behavior_probabilities": probabilities, "scores_bps": scores,
            "rejected_candidates": rejected, "candidate_snapshot_sha256": snapshots,
            "selected_quote_event_sha256": selected_hash,
            "horizon_outcome_count": count, "model_sha256": model_hash,
            "config_sha256": self.config.digest(),
        }
        receipt_sha = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                               allow_nan=False).encode()).hexdigest()
        receipt = OptionBanditDecision(
            decision_id, horizon_sessions, as_of, action, support,
            MappingProxyType(dict(probabilities)), MappingProxyType(dict(scores)),
            MappingProxyType(dict(rejected)), MappingProxyType(dict(snapshots)), selected_hash,
            count, model_hash, receipt_sha,
        )
        selected_features = contexts.get(action)
        if self.feedback_queue is not None and selected_features is not None:
            try:
                self.feedback_queue.enqueue(
                    decision_id=decision_id,
                    arm_id=action,
                    decision_receipt_sha256=receipt_sha,
                    horizon=RewardHorizonSpec(
                        horizon_id=f"option-{horizon_sessions}-sessions-v1",
                        unit=RewardHorizonUnit.EXCHANGE_SESSION,
                        minimum_elapsed_units=horizon_sessions,
                        minimum_delay_seconds=1,
                        resolution_event="OPTION_HORIZON_CLOSE",
                    ),
                    decided_at=as_of,
                )
            except DelayedFeedbackError as exc:
                raise OptionBanditError(f"could not durably queue option decision: {exc}") from exc
        self._decisions[decision_id] = (receipt, {action: selected_features} if selected_features else {})
        return receipt

    def observe_outcome(self, *, decision_id: str, action: str, net_reward_bps: float,
                        matured_at: datetime, elapsed_sessions: int,
                        evidence: TransitionEvidence, quote_backed: bool,
                        source_event_sha256: str) -> None:
        """Update only from the selected option's mature, quote-backed prospective outcome."""
        if decision_id not in self._decisions:
            raise OptionBanditError("outcome references an unknown decision")
        if decision_id in self._observed:
            raise OptionBanditError("decision outcome has already been applied")
        receipt, contexts = self._decisions[decision_id]
        if action != receipt.action or action == NO_TRADE or action not in contexts:
            raise OptionBanditError("only the selected option arm can update its horizon model")
        if (evidence not in {TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
                             TransitionEvidence.INDEPENDENTLY_ATTESTED_FORWARD}
                or quote_backed is not True):
            raise OptionBanditError("model updates require prospective quote-backed evidence")
        if (not math.isfinite(net_reward_bps)
                or abs(net_reward_bps) > self.config.max_abs_reward_bps):
            raise OptionBanditError("net reward must be finite and inside the frozen reward bound")
        at = _aware(matured_at, "matured_at")
        if at <= receipt.decided_at or type(elapsed_sessions) is not int or elapsed_sessions != receipt.horizon_sessions:
            raise OptionBanditError("outcome must mature after exactly the selected horizon")
        _sha256(source_event_sha256, "source_event_sha256")
        probability = receipt.behavior_probabilities[action]
        if probability <= 0:
            raise OptionBanditError("selected action has no logged behavior support")
        weight = min(1.0 / probability, self.config.max_inverse_propensity_weight)
        vector = np.asarray(contexts[action], dtype=np.float64)
        if self.feedback_queue is not None:
            try:
                self.feedback_queue.settle(
                    settlement_id=f"option-reward:{decision_id}",
                    decision_id=decision_id,
                    arm_id=action,
                    reward_bps=Decimal(str(net_reward_bps)),
                    matured_at=at,
                    elapsed_units=elapsed_sessions,
                    resolution_event="OPTION_HORIZON_CLOSE",
                    source_event_sha256=source_event_sha256,
                )
            except DelayedFeedbackError as exc:
                raise OptionBanditError(f"option reward failed durable maturity gate: {exc}") from exc
        model = self._model(receipt.horizon_sessions)
        model.matrix += weight * np.outer(vector, vector)
        model.target += weight * vector * net_reward_bps
        model.outcome_count += 1
        self._observed.add(decision_id)
        self._logged_rewards[decision_id] = (action, net_reward_bps,
                                             dict(receipt.behavior_probabilities))

    def observe_unknown(self, *, decision_id: str, action: str,
                        reason: UnknownOutcomeReason, observed_at: datetime,
                        source_event_sha256: str) -> None:
        """Record missing/censored/invalid feedback without scoring or zero substitution."""
        if self.feedback_queue is None:
            raise OptionBanditError("unknown option outcomes require the durable feedback queue")
        if decision_id not in self._decisions:
            raise OptionBanditError("unknown outcome references an unknown decision")
        if decision_id in self._observed or decision_id in self._unknown:
            raise OptionBanditError("decision outcome has already been finalized")
        receipt, contexts = self._decisions[decision_id]
        if action != receipt.action or action == NO_TRADE or action not in contexts:
            raise OptionBanditError("unknown outcome must reference the selected option arm")
        at = _aware(observed_at, "observed_at")
        try:
            self.feedback_queue.mark_unknown(
                decision_id=decision_id, reason=reason, observed_at=at,
                source_event_sha256=source_event_sha256,
            )
        except DelayedFeedbackError as exc:
            raise OptionBanditError(f"option unknown outcome could not be durably recorded: {exc}") from exc
        self._unknown.add(decision_id)

    def seed_from_baseline(self, *, decision_id: str, baseline_policy_id: str,
                           arm: OptionBanditArm, decision_at: datetime,
                           behavior_probabilities: Mapping[str, float], net_reward_bps: float,
                           matured_at: datetime, elapsed_sessions: int,
                           evidence: TransitionEvidence, quote_backed: bool,
                           source_event_sha256: str) -> None:
        """Warm a horizon from mature outcomes of a frozen, explicitly logged baseline paper policy.

        This is the cold-start path. It accepts the chosen baseline arm only, requires a positive
        logged propensity and the same prospective quote-backed outcome evidence as online updates.
        Historical/replayed fills cannot seed a model.
        """
        if not decision_id.strip() or decision_id in self._observed or decision_id in self._decisions:
            raise OptionBanditError("baseline decision ID is required and must be unique")
        if not baseline_policy_id.strip() or arm.action_id == NO_TRADE:
            raise OptionBanditError("a frozen baseline policy and executed option arm are required")
        if not behavior_probabilities or arm.action_id not in behavior_probabilities:
            raise OptionBanditError("baseline action must be in its explicit behavior support")
        if (any(not math.isfinite(p) or p < 0 or p > 1 for p in behavior_probabilities.values())
                or not math.isclose(sum(behavior_probabilities.values()), 1.0, abs_tol=1e-9)
                or behavior_probabilities[arm.action_id] <= 0 or not math.isfinite(net_reward_bps)
                or abs(net_reward_bps) > self.config.max_abs_reward_bps):
            raise OptionBanditError("baseline behavior propensities or net reward are invalid")
        decided = _aware(decision_at, "decision_at")
        matured = _aware(matured_at, "matured_at")
        if (matured - decided < timedelta(seconds=1) or type(elapsed_sessions) is not int
                or elapsed_sessions != arm.horizon_sessions):
            raise OptionBanditError(
                "baseline outcome must mature after the minimum delay and exactly the arm horizon"
            )
        if (evidence not in {TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
                             TransitionEvidence.INDEPENDENTLY_ATTESTED_FORWARD}
                or quote_backed is not True):
            raise OptionBanditError("baseline warm-up requires prospective quote-backed evidence")
        _sha256(arm.quote_event_sha256, "quote_event_sha256")
        _sha256(source_event_sha256, "source_event_sha256")
        arm.validate(feature_count=self.config.feature_count, decision_at=decided, config=self.config)
        if self.feedback_queue is not None:
            baseline_receipt = hashlib.sha256(json.dumps({
                "decision_id": decision_id,
                "baseline_policy_id": baseline_policy_id,
                "arm_sha256": _arm_sha256(arm),
                "decision_at": decided.isoformat(),
                "behavior_probabilities": dict(behavior_probabilities),
                "config_sha256": self.config.digest(),
            }, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
            try:
                self.feedback_queue.enqueue(
                    decision_id=decision_id,
                    arm_id=arm.action_id,
                    decision_receipt_sha256=baseline_receipt,
                    horizon=RewardHorizonSpec(
                        horizon_id=f"option-{arm.horizon_sessions}-sessions-v1",
                        unit=RewardHorizonUnit.EXCHANGE_SESSION,
                        minimum_elapsed_units=arm.horizon_sessions,
                        minimum_delay_seconds=1,
                        resolution_event="OPTION_HORIZON_CLOSE",
                    ),
                    decided_at=decided,
                )
                self.feedback_queue.settle(
                    settlement_id=f"option-reward:{decision_id}",
                    decision_id=decision_id,
                    arm_id=arm.action_id,
                    reward_bps=Decimal(str(net_reward_bps)),
                    matured_at=matured,
                    elapsed_units=elapsed_sessions,
                    resolution_event="OPTION_HORIZON_CLOSE",
                    source_event_sha256=source_event_sha256,
                )
            except DelayedFeedbackError as exc:
                raise OptionBanditError(f"baseline option outcome failed durable maturity gate: {exc}") from exc
        vector = np.asarray((1.0, *arm.features), dtype=np.float64)
        weight = min(1.0 / behavior_probabilities[arm.action_id],
                     self.config.max_inverse_propensity_weight)
        model = self._model(arm.horizon_sessions)
        model.matrix += weight * np.outer(vector, vector)
        model.target += weight * vector * net_reward_bps
        model.outcome_count += 1
        self._observed.add(decision_id)
        self._logged_rewards[decision_id] = (arm.action_id, net_reward_bps,
                                             dict(behavior_probabilities))

    def evaluate_policy(self, *, variant_id: str,
                        target_probabilities: Mapping[str, Mapping[str, float]]) -> dict[str, object]:
        """Run support-checked one-step OPE for a fixed target probability map.

        The underlying evaluator reports point estimates only; callers still need dependence-aware
        uncertainty, multiplicity control and a protected prospective cohort for any promotion.
        """
        if set(target_probabilities) != set(self._logged_rewards):
            raise OptionBanditError("target probabilities must cover exactly the matured logged decisions")
        rows = []
        for decision_id, (action, reward, behavior) in sorted(self._logged_rewards.items()):
            target = target_probabilities[decision_id]
            if set(target) != set(behavior):
                raise OptionBanditError("target and behavior policies must share the exact logged action support")
            rows.append(LoggedBanditDecision(decision_id, action, reward, dict(target), dict(behavior)))
        report = evaluate_logged_policy(tuple(rows), variant_id=variant_id,
                                        max_importance_weight=self.config.max_inverse_propensity_weight,
                                        minimum_effective_sample_size=2.0)
        return {**report, "policy_config_sha256": self.config.digest(),
                "horizon_models": self.summary()["horizons"],
                "promotion_authorized": False}

    def summary(self) -> dict[str, object]:
        horizons = {str(horizon): {"matured_outcomes": model.outcome_count,
                                    "model_sha256": self._model_hash(horizon)}
                    for horizon, model in sorted(self._models.items())}
        body: dict[str, object] = {
            "schema": "fb.learning.contextual-option-bandit.v1",
            "policy_config_sha256": self.config.digest(),
            "decision_count": len(self._decisions),
            "observed_option_outcome_count": len(self._observed),
            "unknown_option_outcome_count": len(self._unknown),
            "horizons": horizons,
            "research_only": True,
            "durable": False,
            "promotion_authorized": False,
        }
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return {**body, "summary_sha256": hashlib.sha256(canonical.encode()).hexdigest()}

    def _model(self, horizon: int) -> _HorizonModel:
        model = self._models.get(horizon)
        if model is None:
            model = _HorizonModel(np.eye(self._dimension, dtype=np.float64) * self.config.ridge_lambda,
                                  np.zeros(self._dimension, dtype=np.float64))
            self._models[horizon] = model
        return model

    def _model_hash(self, horizon: int) -> str:
        model = self._models.get(horizon)
        body = {"horizon_sessions": horizon, "count": 0 if model is None else model.outcome_count,
                "matrix": [] if model is None else model.matrix.tolist(),
                "target": [] if model is None else model.target.tolist(),
                "config_sha256": self.config.digest()}
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()

    def _sample(self, decision_id: str, probabilities: Mapping[str, float]) -> str:
        digest = hashlib.sha256(f"{self.config.seed}:{decision_id}".encode()).digest()
        draw = int.from_bytes(digest[:8], "big") / 2**64
        cumulative = 0.0
        for action in sorted(probabilities):
            cumulative += probabilities[action]
            if draw < cumulative:
                return action
        return sorted(probabilities)[-1]


def _arm_sha256(arm: OptionBanditArm) -> str:
    def safe(value: object) -> object:
        if isinstance(value, datetime):
            try:
                return _aware(value, "candidate timestamp").isoformat()
            except OptionBanditError:
                return str(value)
        if isinstance(value, float) and not math.isfinite(value):
            return repr(value)
        if isinstance(value, tuple):
            return [safe(item) for item in value]
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        return repr(value)

    body = {name: safe(getattr(arm, name)) for name in arm.__dataclass_fields__}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()

__all__ = [
    "ContextualOptionBandit", "NO_TRADE", "OptionBanditArm", "OptionBanditConfig",
    "OptionBanditDecision", "OptionBanditError",
]
