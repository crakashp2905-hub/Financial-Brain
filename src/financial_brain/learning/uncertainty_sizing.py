"""Research-only uncertainty abstention and stress-budgeted fractional sizing."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass


class UncertaintySizingError(ValueError):
    """Invalid uncertainty interval, cost, or risk-budget input."""


@dataclass(frozen=True, slots=True)
class UncertaintySizingEvidence:
    bootstrap_lower_return: float
    bootstrap_upper_return: float
    stress_lower_return: float
    transaction_cost_fraction: float
    remaining_risk_budget_fraction: float
    maximum_allocation_fraction: float
    minimum_net_edge_fraction: float = 0.0


@dataclass(frozen=True, slots=True)
class UncertaintySizingDecision:
    abstain: bool
    allocation_fraction: float
    bootstrap_net_lower_bound: float
    stress_net_lower_bound: float
    stress_loss_per_unit_fraction: float
    rejection_reasons: tuple[str, ...]
    decision_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False


def decide_uncertainty_aware_size(evidence: UncertaintySizingEvidence) -> UncertaintySizingDecision:
    """Abstain unless bootstrap net LCB clears hurdle; size to stress loss budget."""
    if not isinstance(evidence, UncertaintySizingEvidence):
        raise UncertaintySizingError("typed uncertainty-sizing evidence is required")
    values = (evidence.bootstrap_lower_return, evidence.bootstrap_upper_return,
              evidence.stress_lower_return, evidence.transaction_cost_fraction,
              evidence.remaining_risk_budget_fraction, evidence.maximum_allocation_fraction,
              evidence.minimum_net_edge_fraction)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
           for value in values):
        raise UncertaintySizingError("all return, cost and sizing inputs must be finite numbers")
    if evidence.bootstrap_lower_return > evidence.bootstrap_upper_return:
        raise UncertaintySizingError("bootstrap interval must be ordered")
    if (evidence.transaction_cost_fraction < 0 or evidence.remaining_risk_budget_fraction < 0
            or not 0 < evidence.maximum_allocation_fraction <= 1
            or evidence.minimum_net_edge_fraction < 0):
        raise UncertaintySizingError("cost/hurdle must be nonnegative and size/budget within valid bounds")
    bootstrap_net_lcb = evidence.bootstrap_lower_return - evidence.transaction_cost_fraction
    stress_net_lcb = evidence.stress_lower_return - evidence.transaction_cost_fraction
    stress_loss = max(0.0, -stress_net_lcb)
    reasons: list[str] = []
    if bootstrap_net_lcb <= evidence.minimum_net_edge_fraction:
        reasons.append("BOOTSTRAP_NET_LOWER_BOUND_BELOW_HURDLE")
    if evidence.remaining_risk_budget_fraction <= 0:
        reasons.append("NO_REMAINING_RISK_BUDGET")
    if reasons:
        allocation = 0.0
    elif stress_loss > 0:
        allocation = min(evidence.maximum_allocation_fraction,
                         evidence.remaining_risk_budget_fraction / stress_loss)
    else:
        allocation = evidence.maximum_allocation_fraction
    body = {"schema": "fb.learning.uncertainty_sizing.v1",
            "evidence": {name: getattr(evidence, name) for name in evidence.__dataclass_fields__},
            "bootstrap_net_lcb": bootstrap_net_lcb, "stress_net_lcb": stress_net_lcb,
            "stress_loss_per_unit_fraction": stress_loss, "allocation_fraction": allocation,
            "abstain": bool(reasons), "rejection_reasons": reasons,
            "research_only": True, "promotion_authorized": False}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return UncertaintySizingDecision(bool(reasons), allocation, bootstrap_net_lcb,
                                     stress_net_lcb, stress_loss, tuple(reasons), digest)


__all__ = ["UncertaintySizingDecision", "UncertaintySizingError", "UncertaintySizingEvidence",
           "decide_uncertainty_aware_size"]
