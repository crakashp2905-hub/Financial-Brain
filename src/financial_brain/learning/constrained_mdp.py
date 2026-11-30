"""Research Lagrangian objective separated from hard execution risk decisions."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass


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


__all__ = ["ConstrainedMDPError", "ConstrainedStep", "constrained_mdp_step",
           "update_lagrange_multiplier"]
