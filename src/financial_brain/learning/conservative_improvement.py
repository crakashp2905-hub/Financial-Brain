"""Conservative policy replacement gate with champion/CASH fallback."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from enum import StrEnum


class ConservativeGateError(ValueError):
    """Invalid conservative candidate-improvement evidence."""


class FallbackAction(StrEnum):
    CANDIDATE = "CANDIDATE"
    CHAMPION = "CHAMPION"
    CASH = "CASH"


@dataclass(frozen=True, slots=True)
class ConservativeImprovementEvidence:
    candidate_id: str
    estimated_improvement: float
    standard_error: float
    confidence_multiplier: float
    incremental_cost: float
    evaluation_error_bound: float
    champion_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.candidate_id, str) or not self.candidate_id.strip():
            raise ConservativeGateError("candidate identity is required")
        if self.champion_id is not None and (not isinstance(self.champion_id, str) or not self.champion_id.strip()):
            raise ConservativeGateError("champion identity must be nonempty when present")
        values = (self.estimated_improvement, self.standard_error, self.confidence_multiplier,
                  self.incremental_cost, self.evaluation_error_bound)
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
               for value in values):
            raise ConservativeGateError("all estimate and uncertainty inputs must be finite numbers")
        if self.standard_error < 0 or self.confidence_multiplier <= 0:
            raise ConservativeGateError("standard error must be nonnegative and multiplier positive")
        if self.incremental_cost < 0 or self.evaluation_error_bound < 0:
            raise ConservativeGateError("cost and evaluation-error bounds must be nonnegative")


@dataclass(frozen=True, slots=True)
class ConservativeImprovementDecision:
    candidate_id: str
    lower_confidence_bound: float
    required_improvement: float
    selected_action: FallbackAction
    selected_policy_id: str | None
    candidate_accepted: bool
    reason: str
    decision_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False


def decide_conservative_improvement(
    evidence: ConservativeImprovementEvidence,
) -> ConservativeImprovementDecision:
    """Select candidate only when uncertainty-adjusted lift clears all penalties."""
    if not isinstance(evidence, ConservativeImprovementEvidence):
        raise ConservativeGateError("typed conservative improvement evidence is required")
    lcb = evidence.estimated_improvement - evidence.confidence_multiplier * evidence.standard_error
    required = evidence.incremental_cost + evidence.evaluation_error_bound
    accepted = lcb > required
    if accepted:
        action, policy_id, reason = FallbackAction.CANDIDATE, evidence.candidate_id, "LCB_EXCEEDS_COST_AND_ERROR"
    elif evidence.champion_id is not None:
        action, policy_id, reason = FallbackAction.CHAMPION, evidence.champion_id, "UNCERTAIN_LIFT_FALLS_BACK_TO_CHAMPION"
    else:
        action, policy_id, reason = FallbackAction.CASH, None, "UNCERTAIN_LIFT_FALLS_BACK_TO_CASH"
    body = {"schema": "fb.learning.conservative_improvement.v1",
            "candidate_id": evidence.candidate_id,
            "estimated_improvement": evidence.estimated_improvement,
            "standard_error": evidence.standard_error,
            "confidence_multiplier": evidence.confidence_multiplier,
            "incremental_cost": evidence.incremental_cost,
            "evaluation_error_bound": evidence.evaluation_error_bound,
            "champion_id": evidence.champion_id, "lcb": lcb, "required": required,
            "selected_action": action.value, "selected_policy_id": policy_id,
            "candidate_accepted": accepted, "reason": reason,
            "promotion_authorized": False}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return ConservativeImprovementDecision(evidence.candidate_id, lcb, required, action,
                                           policy_id, accepted, reason, digest)


__all__ = ["ConservativeGateError", "ConservativeImprovementDecision",
           "ConservativeImprovementEvidence", "FallbackAction",
           "decide_conservative_improvement"]
