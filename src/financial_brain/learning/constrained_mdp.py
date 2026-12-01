"""Research Lagrangian objective separated from hard execution risk decisions."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Mapping

from .iql import IQLReport, IQLTransition, fit_tabular_iql
from .risk_limit_freeze import (
    RiskLimitFreezeError, RiskLimitTrainingState, risk_limit_training_state_sha256,
)


class ConstrainedMDPError(ValueError):
    """Invalid constrained-MDP reward or dual update input."""


@dataclass(frozen=True, slots=True)
class ConstrainedStep:
    economic_reward: float
    risk_cost: float
    risk_limit: float
    lagrange_multiplier: float
    research_objective: float
    hard_risk_reasons: tuple[str, ...]
    action_permitted: bool
    receipt_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False


@dataclass(frozen=True, slots=True)
class ConstrainedIQLTransition:
    """Logged IQL transition with separately measured constraint cost and hard-gate evidence."""

    state: str
    action: str
    economic_reward: float
    risk_cost: float
    risk_limit: float
    next_state: str | None
    terminal: bool


@dataclass(frozen=True, slots=True)
class ConstrainedIQLReport:
    learner: IQLReport
    hard_risk_reasons: Mapping[tuple[str, str], tuple[str, ...]]
    permitted_action_probabilities: Mapping[str, Mapping[str, float]]
    lagrange_multiplier: float
    risk_limit_state_sha256: str
    report_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False


def fit_constrained_tabular_iql(
    rows: tuple[ConstrainedIQLTransition, ...], *,
    hard_risk_reasons: Mapping[tuple[str, str], tuple[str, ...]],
    lagrange_multiplier: float,
    gamma: float = 0.99,
    expectile: float = 0.7,
    temperature: float = 3.0,
    max_advantage_weight: float = 100.0,
    max_abs_reward: float = 1_000_000.0,
    iterations: int = 100,
    risk_limit_training_state: RiskLimitTrainingState | None = None,
    risk_limit_name: str = "risk_limit",
    trusted_actor_public_keys: Mapping[str, bytes] | None = None,
) -> ConstrainedIQLReport:
    """Fit IQL on a Lagrangian research reward, then apply independent hard-gate results.

    The gate must supply one immutable reason tuple for every observed state/action pair.
    A missing result fails closed. The learner cannot alter these reasons or authorize
    actions; only actions with an empty external reason tuple retain policy probability.
    """
    if not isinstance(rows, tuple) or not rows or any(
        not isinstance(row, ConstrainedIQLTransition) for row in rows
    ):
        raise ConstrainedMDPError("typed nonempty constrained transition tuple is required")
    if (isinstance(lagrange_multiplier, bool) or not isinstance(lagrange_multiplier, (int, float))
            or not math.isfinite(lagrange_multiplier) or lagrange_multiplier < 0):
        raise ConstrainedMDPError("Lagrangian multiplier must be finite and nonnegative")
    if risk_limit_training_state is None:
        raise ConstrainedMDPError("a verified risk-limit training state is mandatory")
    if not isinstance(risk_limit_name, str) or not risk_limit_name.strip():
        raise ConstrainedMDPError("risk-limit configuration field name is required")
    try:
        risk_limit_state_sha256 = risk_limit_training_state_sha256(
            risk_limit_training_state,
            trusted_actor_public_keys=trusted_actor_public_keys,
        )
    except RiskLimitFreezeError as exc:
        raise ConstrainedMDPError(f"risk-limit training state is invalid: {exc}") from exc
    configured_limits = dict(risk_limit_training_state.current.limits)
    if risk_limit_name not in configured_limits or configured_limits[risk_limit_name] < 0:
        raise ConstrainedMDPError("named nonnegative limit is missing from the frozen training state")
    if any(row.risk_limit != configured_limits[risk_limit_name] for row in rows):
        raise ConstrainedMDPError("training rows change the frozen risk limit")
    keys = {(row.state, row.action) for row in rows}
    if not isinstance(hard_risk_reasons, Mapping) or set(hard_risk_reasons) != keys:
        raise ConstrainedMDPError("independent hard-gate reasons are required for every logged action")
    checked_reasons: dict[tuple[str, str], tuple[str, ...]] = {}
    for key, reasons in hard_risk_reasons.items():
        if (not isinstance(key, tuple) or len(key) != 2
                or not isinstance(reasons, tuple)
                or any(not isinstance(reason, str) or not reason.strip() for reason in reasons)):
            raise ConstrainedMDPError("hard-gate evidence must map state/action pairs to reason tuples")
        checked_reasons[key] = reasons

    transformed: list[IQLTransition] = []
    for row in rows:
        step = constrained_mdp_step(
            economic_reward=row.economic_reward, risk_cost=row.risk_cost,
            risk_limit=row.risk_limit, lagrange_multiplier=float(lagrange_multiplier),
        )
        transformed.append(IQLTransition(row.state, row.action, step.research_objective,
                                         row.next_state, row.terminal))
    learner = fit_tabular_iql(
        tuple(transformed), gamma=gamma, expectile=expectile, temperature=temperature,
        max_advantage_weight=max_advantage_weight, max_abs_reward=max_abs_reward,
        iterations=iterations, risk_limit_training_state=risk_limit_training_state,
        trusted_actor_public_keys=trusted_actor_public_keys,
    )
    permitted: dict[str, dict[str, float]] = {}
    for state, probabilities in learner.policy_probabilities.items():
        allowed = {action: probability for action, probability in probabilities.items()
                   if not checked_reasons[(state, action)]}
        total = math.fsum(allowed.values())
        permitted[state] = ({action: probability / total for action, probability in allowed.items()}
                            if total > 0 else {})
    body = {
        "schema": "fb.learning.constrained_tabular_iql.v1",
        "learner_report_sha256": learner.report_sha256,
        "lagrange_multiplier": float(lagrange_multiplier),
        "hard_risk_reasons": [[state, action, list(reasons)]
                               for (state, action), reasons in sorted(checked_reasons.items())],
        "permitted_action_probabilities": {state: dict(sorted(policy.items()))
                                           for state, policy in sorted(permitted.items())},
        "risk_limit_state_sha256": risk_limit_state_sha256,
        "research_only": True,
        "promotion_authorized": False,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return ConstrainedIQLReport(learner, checked_reasons, permitted,
                                float(lagrange_multiplier), risk_limit_state_sha256, digest)


def constrained_mdp_step(*, economic_reward: float, risk_cost: float,
                         risk_limit: float, lagrange_multiplier: float,
                         hard_risk_reasons: tuple[str, ...] = ()) -> ConstrainedStep:
    """Compute reward-minus-constraint penalty; hard violations independently block."""
    values = (economic_reward, risk_cost, risk_limit, lagrange_multiplier)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
           for value in values):
        raise ConstrainedMDPError("reward, risk cost, limit, and multiplier must be finite numbers")
    if risk_cost < 0 or risk_limit < 0 or lagrange_multiplier < 0:
        raise ConstrainedMDPError("risk cost, limit, and multiplier must be nonnegative")
    if not isinstance(hard_risk_reasons, tuple) or any(
            not isinstance(reason, str) or not reason.strip() for reason in hard_risk_reasons):
        raise ConstrainedMDPError("hard risk reasons must be an immutable tuple of nonempty strings")
    objective = economic_reward - lagrange_multiplier * max(0.0, risk_cost - risk_limit)
    body = {"schema": "fb.learning.constrained_mdp_step.v1", "economic_reward": economic_reward,
            "risk_cost": risk_cost, "risk_limit": risk_limit,
            "lagrange_multiplier": lagrange_multiplier, "research_objective": objective,
            "hard_risk_reasons": hard_risk_reasons,
            "action_permitted": not hard_risk_reasons, "promotion_authorized": False}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return ConstrainedStep(economic_reward, risk_cost, risk_limit, lagrange_multiplier,
                           objective, hard_risk_reasons, not hard_risk_reasons, digest)


def update_lagrange_multiplier(*, current: float, observed_risk_cost: float,
                               risk_limit: float, dual_learning_rate: float,
                               maximum_multiplier: float) -> float:
    """Projected dual ascent; the multiplier changes research objective only."""
    values = (current, observed_risk_cost, risk_limit, dual_learning_rate, maximum_multiplier)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
           for value in values):
        raise ConstrainedMDPError("dual-update inputs must be finite numbers")
    if (current < 0 or observed_risk_cost < 0 or risk_limit < 0
            or dual_learning_rate <= 0 or maximum_multiplier < 0 or current > maximum_multiplier):
        raise ConstrainedMDPError("dual-update values are outside valid nonnegative bounds")
    updated = current + dual_learning_rate * (observed_risk_cost - risk_limit)
    return min(maximum_multiplier, max(0.0, updated))


__all__ = ["ConstrainedIQLReport", "ConstrainedIQLTransition", "ConstrainedMDPError",
           "ConstrainedStep", "constrained_mdp_step", "fit_constrained_tabular_iql",
           "update_lagrange_multiplier"]
