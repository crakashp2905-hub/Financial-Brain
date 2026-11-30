"""Fail-closed prerequisites for beginning deep-RL research experiments."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from financial_brain.forward_edge.evidence_labels import EvidenceClass


class DeepRLGateError(ValueError):
    """Malformed evidence or threshold configuration for deep-RL research."""


class EvidenceFamily(StrEnum):
    SUPERVISED = "SUPERVISED"
    SIMPLE_POLICY = "SIMPLE_POLICY"


class DeepRLGateStatus(StrEnum):
    ALLOWED_FOR_RESEARCH = "ALLOWED_FOR_RESEARCH"
    BLOCKED = "BLOCKED"


_VERIFIABLE_FORWARD_CLASSES = frozenset({
    EvidenceClass.PROSPECTIVELY_OBSERVED_SESSION,
    EvidenceClass.INDEPENDENTLY_ATTESTED_FORWARD,
})


@dataclass(frozen=True, slots=True)
class DeepRLPrerequisiteEvidence:
    evidence_family: EvidenceFamily
    evidence_class: EvidenceClass
    matched_net_alpha_lcb_bps: Decimal
    effective_observations: float
    independent_sessions: int
    baseline_registry_sha256: str
    matched_comparison_sha256: str
    outcome_evidence_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.evidence_family, EvidenceFamily):
            raise DeepRLGateError("evidence_family must use the closed EvidenceFamily enum")
        if not isinstance(self.evidence_class, EvidenceClass):
            raise DeepRLGateError("evidence_class must use the derived EvidenceClass enum")
        if (not isinstance(self.matched_net_alpha_lcb_bps, Decimal)
                or not self.matched_net_alpha_lcb_bps.is_finite()):
            raise DeepRLGateError("matched after-cost lower bound must be a finite Decimal")
        if (isinstance(self.effective_observations, bool)
                or not math.isfinite(self.effective_observations)
                or self.effective_observations < 0):
            raise DeepRLGateError("effective observations must be finite and nonnegative")
        if type(self.independent_sessions) is not int or self.independent_sessions < 0:
            raise DeepRLGateError("independent session count must be a nonnegative integer")
        for name in ("baseline_registry_sha256", "matched_comparison_sha256",
                     "outcome_evidence_sha256"):
            value = getattr(self, name)
            if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
                raise DeepRLGateError(f"{name} must be a lowercase SHA-256 digest")


@dataclass(frozen=True, slots=True)
class DeepRLGateResult:
    status: DeepRLGateStatus
    reasons: tuple[str, ...]
    minimum_effective_observations: float
    minimum_independent_sessions: int
    evidence_sha256: str
    decision_sha256: str


def assess_deep_rl_entry(
    evidence: DeepRLPrerequisiteEvidence, *,
    minimum_effective_observations: float = 100.0,
    minimum_independent_sessions: int = 60,
) -> DeepRLGateResult:
    """Allow deep-RL research only after prospective simple-method evidence passes.

    ALLOWED means research may be proposed; it is not trial authorization,
    production permission, or a claim that RL is likely to improve returns.
    """
    if (isinstance(minimum_effective_observations, bool)
            or not math.isfinite(minimum_effective_observations)
            or minimum_effective_observations <= 0
            or type(minimum_independent_sessions) is not int
            or minimum_independent_sessions < 1):
        raise DeepRLGateError("minimum evidence thresholds must be positive and finite")
    reasons = []
    if evidence.evidence_class not in _VERIFIABLE_FORWARD_CLASSES:
        reasons.append("NON_PROSPECTIVE_EVIDENCE")
    if evidence.matched_net_alpha_lcb_bps <= 0:
        reasons.append("AFTER_COST_ADVANTAGE_NOT_DEMONSTRATED")
    if evidence.effective_observations < minimum_effective_observations:
        reasons.append("EFFECTIVE_SAMPLE_TOO_SMALL")
    if evidence.independent_sessions < minimum_independent_sessions:
        reasons.append("INDEPENDENT_SESSION_SAMPLE_TOO_SMALL")
    status = DeepRLGateStatus.BLOCKED if reasons else DeepRLGateStatus.ALLOWED_FOR_RESEARCH
    payload = {
        "evidence_family": evidence.evidence_family.value,
        "evidence_class": evidence.evidence_class.value,
        "net_alpha_lcb_bps": str(evidence.matched_net_alpha_lcb_bps),
        "effective_observations": evidence.effective_observations,
        "independent_sessions": evidence.independent_sessions,
        "baseline_registry_sha256": evidence.baseline_registry_sha256,
        "matched_comparison_sha256": evidence.matched_comparison_sha256,
        "outcome_evidence_sha256": evidence.outcome_evidence_sha256,
        "minimum_effective_observations": minimum_effective_observations,
        "minimum_independent_sessions": minimum_independent_sessions,
        "status": status.value, "reasons": reasons,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode("utf-8")).hexdigest()
    evidence_digest = hashlib.sha256(json.dumps({
        key: payload[key] for key in (
            "evidence_family", "evidence_class", "net_alpha_lcb_bps",
            "effective_observations", "independent_sessions",
            "baseline_registry_sha256", "matched_comparison_sha256",
            "outcome_evidence_sha256",
        )
    }, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
    return DeepRLGateResult(status, tuple(reasons), minimum_effective_observations,
                            minimum_independent_sessions, evidence_digest, digest)


__all__ = [
    "DeepRLGateError", "DeepRLGateResult", "DeepRLGateStatus",
    "DeepRLPrerequisiteEvidence", "EvidenceFamily", "assess_deep_rl_entry",
]
