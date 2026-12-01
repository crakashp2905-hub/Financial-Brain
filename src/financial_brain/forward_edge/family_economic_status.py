"""Frozen, evidence-bound economic lifecycle labels for strategy families."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from enum import StrEnum


class FamilyStatusError(ValueError):
    """Family evidence or preregistered economic classification policy is invalid."""


class FamilyEconomicStatus(StrEnum):
    REJECTED = "REJECTED"
    SHADOW = "SHADOW"
    PAPER_UNPROVEN = "PAPER_UNPROVEN"
    PAPER_PROMISING = "PAPER_PROMISING"
    PAPER_CONFIRMED = "PAPER_CONFIRMED"
    CASH_REVIEW_ONLY = "CASH_REVIEW_ONLY"
    BROKER_APPROVAL_ELIGIBLE = "BROKER_APPROVAL_ELIGIBLE"


class GateState(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


_SHA = re.compile(r"^[0-9a-f]{64}$")
_GATES = (
    "paper_observation", "predictive_skill", "positive_after_cost_candidate", "risk_acceptance",
    "independent_forward_custody", "positive_net_alpha_lcb", "cost_stress_robust",
    "cash_controls", "regulatory_compliance", "broker_permissions", "broker_rehearsal",
    "human_broker_approval",
)
_CONFIRMATION_GATES = (
    "independent_forward_custody", "positive_net_alpha_lcb", "cost_stress_robust", "risk_acceptance",
)
_CASH_GATES = ("cash_controls", "regulatory_compliance", "broker_permissions", "broker_rehearsal")


def _utc(value: datetime, label: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise FamilyStatusError(f"{label} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class FrozenFamilyClassificationPolicy:
    policy_id: str
    frozen_at_utc: datetime
    first_eligible_session: date
    minimum_confirmed_sessions: int = 60

    def __post_init__(self) -> None:
        if not self.policy_id.strip():
            raise FamilyStatusError("policy_id is required")
        if _utc(self.frozen_at_utc, "policy freeze time").date() >= self.first_eligible_session:
            raise FamilyStatusError("classification policy must be frozen before its first eligible session")
        if type(self.minimum_confirmed_sessions) is not int or self.minimum_confirmed_sessions < 60:
            raise FamilyStatusError("confirmed status requires a frozen minimum of at least 60 sessions")

    def body(self) -> dict[str, object]:
        return {"policy_id": self.policy_id,
                "frozen_at_utc": _utc(self.frozen_at_utc, "policy freeze time").isoformat(),
                "first_eligible_session": self.first_eligible_session.isoformat(),
                "minimum_confirmed_sessions": self.minimum_confirmed_sessions,
                "required_gates": list(_GATES)}

    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class FamilyGateEvidence:
    gate_id: str
    state: GateState
    evaluated_at_utc: datetime
    source_sha256: str

    def __post_init__(self) -> None:
        if self.gate_id not in _GATES or not isinstance(self.state, GateState):
            raise FamilyStatusError("gate ID and state must use the frozen gate catalog")
        _utc(self.evaluated_at_utc, "gate evaluation time")
        if not _SHA.fullmatch(self.source_sha256):
            raise FamilyStatusError("every family gate requires a lowercase source SHA-256")


@dataclass(frozen=True, slots=True)
class FamilyAssessment:
    family_id: str
    evidence_tier: str
    as_of_utc: datetime
    observed_sessions: int
    gates: tuple[FamilyGateEvidence, ...]
    cash_review_requested: bool = False


def classify_family_status(*, policy: FrozenFamilyClassificationPolicy,
                            assessment: FamilyAssessment) -> dict[str, object]:
    """Return one conservative family label; no outcome grants live or broker authority."""
    if not isinstance(policy, FrozenFamilyClassificationPolicy) or not isinstance(assessment, FamilyAssessment):
        raise FamilyStatusError("typed frozen policy and family assessment are required")
    if not assessment.family_id.strip():
        raise FamilyStatusError("family_id is required")
    as_of = _utc(assessment.as_of_utc, "assessment as-of")
    if as_of.date() < policy.first_eligible_session:
        raise FamilyStatusError("family assessment predates the frozen evaluation window")
    if type(assessment.observed_sessions) is not int or assessment.observed_sessions < 0:
        raise FamilyStatusError("observed_sessions must be a nonnegative integer")
    if type(assessment.cash_review_requested) is not bool:
        raise FamilyStatusError("cash_review_requested must be explicit")
    if assessment.evidence_tier not in {"SHADOW", "LOCAL_PAPER", "INDEPENDENT_FORWARD"}:
        raise FamilyStatusError("unsupported family evidence tier")
    gate_ids = [row.gate_id for row in assessment.gates]
    if len(gate_ids) != len(set(gate_ids)) or set(gate_ids) != set(_GATES):
        raise FamilyStatusError("assessment must provide exactly one row for every frozen gate")
    if any(_utc(row.evaluated_at_utc, "gate evaluation time") > as_of for row in assessment.gates):
        raise FamilyStatusError("gate evidence cannot be evaluated after the assessment as-of")
    gates = {row.gate_id: row.state for row in assessment.gates}

    reasons: list[str] = []
    if assessment.evidence_tier == "SHADOW":
        status = FamilyEconomicStatus.SHADOW
        reasons.append("SHADOW_EVIDENCE_HAS_NO_PAPER_EXECUTION")
    elif gates["paper_observation"] is GateState.FAIL:
        status = FamilyEconomicStatus.REJECTED
        reasons.append("PAPER_OBSERVATION_GATE_FAILED")
    elif assessment.observed_sessions < 1 or gates["paper_observation"] is GateState.UNKNOWN:
        status = FamilyEconomicStatus.PAPER_UNPROVEN
        reasons.append("PROSPECTIVE_PAPER_EVIDENCE_INSUFFICIENT")
    elif any(gates[name] is GateState.FAIL for name in
             ("predictive_skill", "positive_after_cost_candidate", "risk_acceptance")):
        status = FamilyEconomicStatus.REJECTED
        reasons.extend(f"{name.upper()}_FAILED" for name in
                       ("predictive_skill", "positive_after_cost_candidate", "risk_acceptance")
                       if gates[name] is GateState.FAIL)
    elif any(gates[name] is not GateState.PASS for name in
             ("predictive_skill", "positive_after_cost_candidate", "risk_acceptance")):
        status = FamilyEconomicStatus.PAPER_UNPROVEN
        reasons.append("CANDIDATE_QUALITY_GATES_NOT_ALL_PASSED")
    else:
        status = FamilyEconomicStatus.PAPER_PROMISING
        reasons.append("AFTER_COST_CANDIDATE_PASSES_BUT_CONFIRMATION_IS_INCOMPLETE")
        confirmation_passed = (
            assessment.evidence_tier == "INDEPENDENT_FORWARD"
            and assessment.observed_sessions >= policy.minimum_confirmed_sessions
            and all(gates[name] is GateState.PASS for name in _CONFIRMATION_GATES)
        )
        hard_confirmation_failure = (
            assessment.observed_sessions >= policy.minimum_confirmed_sessions
            and any(gates[name] is GateState.FAIL for name in _CONFIRMATION_GATES)
        )
        if hard_confirmation_failure:
            status = FamilyEconomicStatus.REJECTED
            reasons = [f"{name.upper()}_FAILED" for name in _CONFIRMATION_GATES
                       if gates[name] is GateState.FAIL]
        elif confirmation_passed:
            reasons = ["INDEPENDENT_FORWARD_ECONOMIC_CONFIRMATION_GATES_PASSED"]
            if not assessment.cash_review_requested:
                status = FamilyEconomicStatus.PAPER_CONFIRMED
                reasons.append("CASH_REVIEW_NOT_REQUESTED")
            elif not all(gates[name] is GateState.PASS for name in _CASH_GATES):
                status = FamilyEconomicStatus.CASH_REVIEW_ONLY
                reasons.append("CASH_OR_BROKER_OPERATING_GATES_INCOMPLETE")
            elif gates["human_broker_approval"] is GateState.FAIL:
                status = FamilyEconomicStatus.CASH_REVIEW_ONLY
                reasons.append("HUMAN_BROKER_APPROVAL_DENIED")
            else:
                status = FamilyEconomicStatus.BROKER_APPROVAL_ELIGIBLE
                reasons.append("HUMAN_BROKER_APPROVAL_RECORDED" if
                               gates["human_broker_approval"] is GateState.PASS
                               else "HUMAN_BROKER_APPROVAL_REMAINS_SEPARATE")

    body: dict[str, object] = {
        "schema": "fb.strategy-family-economic-status.v1",
        "family_id": assessment.family_id,
        "status": status.value,
        "policy_sha256": policy.sha256(),
        "assessment_as_of_utc": as_of.isoformat(),
        "evidence_tier": assessment.evidence_tier,
        "observed_sessions": assessment.observed_sessions,
        "minimum_confirmed_sessions": policy.minimum_confirmed_sessions,
        "gate_states": {name: gates[name].value for name in _GATES},
        "gate_source_sha256": {row.gate_id: row.source_sha256
                               for row in sorted(assessment.gates, key=lambda gate: gate.gate_id)},
        "reasons": reasons,
        "live_trading_authorized": False,
        "broker_orders_authorized": False,
    }
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return body
