"""Deterministic frozen-policy shadow replay against equal-weight and best-past-arm controls."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .trajectory import TransitionEvidence

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CASH = "CASH"


class BanditShadowError(ValueError):
    """Invalid frozen policy identity, point-in-time outcome, or replay chronology."""


def _aware(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise BanditShadowError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _sha(value: str, name: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise BanditShadowError(f"{name} must be lowercase SHA-256")
    return value


@dataclass(frozen=True, slots=True)
class ShadowArmOutcome:
    """Mature prospective gross return and explicit costs for one virtual arm."""

    arm_id: str
    gross_return_bps: float
    transaction_cost_bps: float
    quote_backed: bool
    source_event_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.arm_id, str) or not self.arm_id.strip():
            raise BanditShadowError("outcome arm identity is required")
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) for value in
               (self.gross_return_bps, self.transaction_cost_bps)):
            raise BanditShadowError("gross return and transaction costs must be finite numbers")
        if self.transaction_cost_bps < 0 or type(self.quote_backed) is not bool:
            raise BanditShadowError("transaction costs must be nonnegative and quote backing explicit")
        _sha(self.source_event_sha256, "source_event_sha256")
        if self.arm_id == _CASH and (self.gross_return_bps != 0 or self.transaction_cost_bps != 0):
            raise BanditShadowError("CASH baseline return and costs must be zero")

    @property
    def net_return_bps(self) -> float:
        return self.gross_return_bps - self.transaction_cost_bps


@dataclass(frozen=True, slots=True)
class FrozenShadowStep:
    """One frozen decision and its later, quote-backed virtual-paper outcomes."""

    sequence: int
    decision_id: str
    session_id: str
    decided_at: datetime
    matured_at: datetime
    eligible_arms: tuple[str, ...]
    frozen_action: str
    policy_receipt_sha256: str
    cost_schedule_sha256: str
    evidence: TransitionEvidence
    outcomes: tuple[ShadowArmOutcome, ...]

    def __post_init__(self) -> None:
        if type(self.sequence) is not int or self.sequence < 1:
            raise BanditShadowError("sequence must be a positive integer")
        if any(not isinstance(value, str) or not value.strip()
               for value in (self.decision_id, self.session_id, self.frozen_action)):
            raise BanditShadowError("decision, session, and frozen action identities are required")
        decided = _aware(self.decided_at, "decided_at")
        matured = _aware(self.matured_at, "matured_at")
        if matured <= decided:
            raise BanditShadowError("shadow outcome must mature after its frozen decision")
        if not isinstance(self.eligible_arms, tuple) or _CASH not in self.eligible_arms:
            raise BanditShadowError("eligible support must include permanent CASH fallback")
        if (len(set(self.eligible_arms)) != len(self.eligible_arms)
                or any(not isinstance(arm, str) or not arm.strip() for arm in self.eligible_arms)):
            raise BanditShadowError("eligible arm support must be unique and nonblank")
        if self.frozen_action not in self.eligible_arms:
            raise BanditShadowError("frozen policy action is outside its decision-time eligible support")
        _sha(self.policy_receipt_sha256, "policy_receipt_sha256")
        _sha(self.cost_schedule_sha256, "cost_schedule_sha256")
        if self.evidence not in {
            TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
            TransitionEvidence.INDEPENDENTLY_ATTESTED_FORWARD,
        }:
            raise BanditShadowError("shadow evaluation requires prospective or independently attested evidence")
        if not isinstance(self.outcomes, tuple) or any(
            not isinstance(outcome, ShadowArmOutcome) for outcome in self.outcomes
        ):
            raise BanditShadowError("typed matured outcomes are required")
        by_arm = {outcome.arm_id: outcome for outcome in self.outcomes}
        if len(by_arm) != len(self.outcomes) or set(by_arm) != set(self.eligible_arms):
            raise BanditShadowError("every eligible arm, and no ineligible arm, needs one matured outcome")
        if any(not outcome.quote_backed for outcome in self.outcomes):
            raise BanditShadowError("every shadow outcome must have quote-backed evidence")
        object.__setattr__(self, "decided_at", decided)
        object.__setattr__(self, "matured_at", matured)


@dataclass(frozen=True, slots=True)
class ShadowDecisionResult:
    sequence: int
    decision_id: str
    policy_arm: str
    policy_net_return_bps: float
    equal_weight_net_return_bps: float
    best_past_arm: str
    best_past_net_return_bps: float
    best_past_history_count: int


@dataclass(frozen=True, slots=True)
class FrozenShadowReport:
    policy_id: str
    policy_sha256: str
    cost_schedule_sha256: str
    decision_count: int
    policy_cumulative_net_bps: float
    equal_weight_cumulative_net_bps: float
    best_past_cumulative_net_bps: float
    decisions: tuple[ShadowDecisionResult, ...]
    report_sha256: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": "fb.learning.frozen-bandit-shadow.v1",
            "policy_id": self.policy_id,
            "policy_sha256": self.policy_sha256,
            "cost_schedule_sha256": self.cost_schedule_sha256,
            "decision_count": self.decision_count,
            "policy_cumulative_net_bps": self.policy_cumulative_net_bps,
            "equal_weight_cumulative_net_bps": self.equal_weight_cumulative_net_bps,
            "best_past_cumulative_net_bps": self.best_past_cumulative_net_bps,
            "decisions": [
                {name: getattr(row, name) for name in row.__dataclass_fields__}
                for row in self.decisions
            ],
            "report_sha256": self.report_sha256,
        }


def evaluate_frozen_shadow(
    steps: tuple[FrozenShadowStep, ...], *, policy_id: str,
    policy_sha256: str, cost_schedule_sha256: str,
) -> FrozenShadowReport:
    """Replay frozen decisions chronologically without using current/future rewards to select.

    Per-step return is simple additive net bps on equal notional. Equal-weight averages
    all currently eligible non-cash arms. Best-past selects the previously observed
    non-cash arm with highest mean net return among current eligible arms; it chooses
    CASH until a positive historical mean is available. Current outcomes enter its
    history only after all three decisions for that step have been scored.
    """
    if not isinstance(policy_id, str) or not policy_id.strip():
        raise BanditShadowError("frozen policy ID is required")
    _sha(policy_sha256, "policy_sha256")
    _sha(cost_schedule_sha256, "cost_schedule_sha256")
    if not isinstance(steps, tuple) or not steps or any(
        not isinstance(step, FrozenShadowStep) for step in steps
    ):
        raise BanditShadowError("nonempty typed frozen shadow steps are required")
    if tuple(step.sequence for step in steps) != tuple(range(1, len(steps) + 1)):
        raise BanditShadowError("steps must be complete and in deterministic sequence order")
    if len({step.decision_id for step in steps}) != len(steps):
        raise BanditShadowError("decision IDs must be unique within a replay")
    if any(step.cost_schedule_sha256 != cost_schedule_sha256 for step in steps):
        raise BanditShadowError("all arms and steps must use the frozen cost schedule")
    if any(later.decided_at < earlier.decided_at
           for earlier, later in zip(steps, steps[1:])):
        raise BanditShadowError("frozen policy decisions must be chronologically ordered")

    historical: dict[str, tuple[int, float]] = {}
    pending_history: list[tuple[datetime, int, dict[str, float]]] = []
    results: list[ShadowDecisionResult] = []
    for step in steps:
        matured_history = sorted(
            (item for item in pending_history if item[0] <= step.decided_at),
            key=lambda item: (item[0], item[1]),
        )
        for _matured_at, _sequence, resolved in matured_history:
            for arm, value in resolved.items():
                count, total = historical.get(arm, (0, 0.0))
                historical[arm] = (count + 1, total + value)
        pending_history = [item for item in pending_history if item[0] > step.decided_at]
        outcomes = {row.arm_id: row.net_return_bps for row in step.outcomes}
        policy_return = outcomes[step.frozen_action]
        non_cash = tuple(arm for arm in step.eligible_arms if arm != _CASH)
        equal_weight = (sum(outcomes[arm] for arm in non_cash) / len(non_cash)
                        if non_cash else 0.0)
        candidates = [arm for arm in non_cash if arm in historical]
        best_arm = _CASH
        best_return = 0.0
        best_count = 0
        if candidates:
            best_arm = min(candidates, key=lambda arm: (-historical[arm][1], arm))
            count, mean = historical[best_arm]
            if mean > 0:
                best_return, best_count = outcomes[best_arm], count
            else:
                best_arm = _CASH
        results.append(ShadowDecisionResult(
            step.sequence, step.decision_id, step.frozen_action, policy_return,
            equal_weight, best_arm, best_return, best_count,
        ))
        pending_history.append((step.matured_at, step.sequence,
                                {arm: outcomes[arm] for arm in non_cash}))

    policy_total = sum(row.policy_net_return_bps for row in results)
    equal_weight_total = sum(row.equal_weight_net_return_bps for row in results)
    best_past_total = sum(row.best_past_net_return_bps for row in results)
    body = {
        "schema": "fb.learning.frozen-bandit-shadow.v1",
        "policy_id": policy_id,
        "policy_sha256": policy_sha256,
        "cost_schedule_sha256": cost_schedule_sha256,
        "decision_count": len(results),
        "policy_cumulative_net_bps": policy_total,
        "equal_weight_cumulative_net_bps": equal_weight_total,
        "best_past_cumulative_net_bps": best_past_total,
        "decisions": [{name: getattr(row, name) for name in row.__dataclass_fields__}
                      for row in results],
    }
    digest = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return FrozenShadowReport(
        policy_id, policy_sha256, cost_schedule_sha256, len(results),
        policy_total, equal_weight_total, best_past_total, tuple(results), digest,
    )


__all__ = [
    "BanditShadowError", "FrozenShadowReport", "FrozenShadowStep", "ShadowArmOutcome",
    "ShadowDecisionResult", "evaluate_frozen_shadow",
]
