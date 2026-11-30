"""Immutable release labels (FE-0152): no artifact may advertise a higher stage than its evidence permits."""
from __future__ import annotations

import hashlib
import json
from enum import IntEnum, StrEnum
from dataclasses import dataclass
from typing import Mapping

from financial_brain.execution.order_policy import PHYSICAL_ORDERS_ENABLED


class ReleaseLabel(IntEnum):
    PAPER_READY = 1
    FORWARD_VERIFIED = 2
    BROKER_READY = 3
    LIVE_APPROVED = 4


class LabelError(PermissionError):
    pass


class EconomicOutcome(StrEnum):
    """Economic research outcome, kept separate from engineering readiness."""

    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    NO_PROFITABLE_STRATEGY_FOUND = "NO_PROFITABLE_STRATEGY_FOUND"
    NO_CONFIRMED_EDGE = "NO_CONFIRMED_EDGE"
    QUALIFYING_CANDIDATE_FOUND = "QUALIFYING_CANDIDATE_FOUND"


def classify_economic_outcome(*, candidate_count: int, evaluated_count: int,
                              qualifying_count: int, evidence_complete: bool,
                              training_reward_positive: bool = False) -> EconomicOutcome:
    """Return an honest economic outcome label from complete, frozen candidate evidence.

    A missing candidate, incomplete evaluation, or a qualifying strategy whose prospective
    results have not completed cannot be reported as proof that no profitable strategy exists.
    ``QUALIFYING_CANDIDATE_FOUND`` denotes a candidate that passed its preregistered research
    gate; it does not claim realized or live profitability.

    ``NO_CONFIRMED_EDGE`` distinguishes a positive training reward from a candidate that also
    passes the prospective economic gates. It is only emitted when the full prospective
    candidate set was evaluated and no candidate qualified.
    """
    counts = (candidate_count, evaluated_count, qualifying_count)
    if any(type(value) is not int or value < 0 for value in counts):
        raise ValueError("economic outcome counts must be non-negative integers")
    if evaluated_count > candidate_count or qualifying_count > evaluated_count:
        raise ValueError("economic outcome counts are internally inconsistent")
    if type(evidence_complete) is not bool:
        raise ValueError("economic evidence completeness must be boolean")
    if type(training_reward_positive) is not bool:
        raise ValueError("training reward state must be boolean")
    if not evidence_complete or candidate_count == 0 or evaluated_count != candidate_count:
        return EconomicOutcome.INSUFFICIENT_EVIDENCE
    if qualifying_count:
        return EconomicOutcome.QUALIFYING_CANDIDATE_FOUND
    if training_reward_positive:
        return EconomicOutcome.NO_CONFIRMED_EDGE
    return EconomicOutcome.NO_PROFITABLE_STRATEGY_FOUND


PRODUCTION_LAUNCH_GATES = (
    "data_rights", "compliance", "liquidity", "cash_positions",
    "unresolved_orders", "forward_evidence",
)


@dataclass(frozen=True, slots=True)
class ProductionLaunchDecision:
    status: str
    blocked_gates: tuple[str, ...]
    reasons: tuple[str, ...]
    report_sha256: str
    launch_permitted: bool = False


def evaluate_production_launch(gates: Mapping[str, str]) -> ProductionLaunchDecision:
    """Fail closed unless all named production evidence gates are green.

    Even an all-green evidence result cannot authorize launch in this build:
    physical order routing is a separate hard-disabled build policy.
    """
    if not isinstance(gates, Mapping):
        raise ValueError("production launch gate mapping is required")
    extras = sorted(set(gates) - set(PRODUCTION_LAUNCH_GATES))
    blocked: list[str] = []
    reasons: list[str] = []
    for name in PRODUCTION_LAUNCH_GATES:
        state = gates.get(name)
        if state not in {"GREEN", "AMBER", "RED"}:
            blocked.append(name)
            reasons.append(f"{name.upper()}_MISSING_OR_UNKNOWN")
        elif state != "GREEN":
            blocked.append(name)
            reasons.append(f"{name.upper()}_{state}")
    if extras:
        blocked.extend(f"UNEXPECTED:{name}" for name in extras)
        reasons.append("UNEXPECTED_GATE_NAMES")
    if not PHYSICAL_ORDERS_ENABLED:
        blocked.append("physical_order_policy")
        reasons.append("PHYSICAL_ORDER_ROUTING_DISABLED_BY_BUILD_POLICY")
    status = "RED" if (not PHYSICAL_ORDERS_ENABLED
                       or any(reason.endswith("_RED") or "MISSING_OR_UNKNOWN" in reason
                              or reason == "UNEXPECTED_GATE_NAMES" for reason in reasons)) else (
        "AMBER" if blocked else "GREEN")
    permitted = status == "GREEN" and PHYSICAL_ORDERS_ENABLED
    body = {"schema": "fb.forward_edge.production_launch_gate.v1",
            "gates": {name: gates.get(name) for name in PRODUCTION_LAUNCH_GATES},
            "unexpected_gate_names": extras,
            "blocked_gates": blocked, "reasons": reasons,
            "status": status, "physical_orders_enabled": PHYSICAL_ORDERS_ENABLED,
            "launch_permitted": permitted}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return ProductionLaunchDecision(status, tuple(blocked), tuple(reasons), digest, permitted)


REQUIRED_CI_CHECKS = (
    "lint_green",
    "types_green",
    "migrations_green",
    "coverage_green",
    "ubuntu_green",
    "windows_green",
)


def ci_quality_gate(evidence: dict) -> bool:
    """Require every quality/platform check and an explicit, nonnegative skip count."""
    skip_count = evidence.get("skip_count")
    return (
        all(evidence.get(key) is True for key in REQUIRED_CI_CHECKS)
        and evidence.get("skip_count_reported") is True
        and isinstance(skip_count, int)
        and not isinstance(skip_count, bool)
        and skip_count >= 0
    )


def highest_label(evidence: dict) -> ReleaseLabel | None:
    """Each label needs everything below it plus its own evidence. Missing keys count as not met."""
    def has(*keys: str) -> bool:
        return all(evidence.get(k) is True for k in keys)

    if (not ci_quality_gate(evidence)
            or not has("tests_green", "protected_records_intact", "physical_orders_disabled")):
        return None
    label = ReleaseLabel.PAPER_READY
    if has("independent_custody_verified", "promotion_grade_verdict") and evidence.get("verified_sessions", 0) >= 60:
        label = ReleaseLabel.FORWARD_VERIFIED
    else:
        return label
    if not has("broker_compliance_verified", "rehearsal_gate_open"):
        return label
    label = ReleaseLabel.BROKER_READY
    if has("owner_live_approval_valid"):
        label = ReleaseLabel.LIVE_APPROVED
    return label


def assert_label_allowed(claimed: ReleaseLabel, evidence: dict) -> None:
    top = highest_label(evidence)
    if top is None or claimed > top:
        raise LabelError(f"{claimed.name} is not supported by the evidence (highest allowed: {top.name if top else 'NONE'})")
