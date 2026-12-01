"""Owner-readable separation of proposed mechanisms, observed associations, and causal design."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from enum import StrEnum

_SHA = re.compile(r"^[0-9a-f]{64}$")


class CausalEvidenceError(ValueError):
    """Causal evidence report inputs are malformed or internally inconsistent."""


class IdentificationMethod(StrEnum):
    NONE = "NONE"
    RANDOMIZED = "RANDOMIZED"
    NATURAL_EXPERIMENT = "NATURAL_EXPERIMENT"
    DIFFERENCE_IN_DIFFERENCES = "DIFFERENCE_IN_DIFFERENCES"
    INSTRUMENTAL_VARIABLE = "INSTRUMENTAL_VARIABLE"
    REGRESSION_DISCONTINUITY = "REGRESSION_DISCONTINUITY"
    OTHER_PREDECLARED = "OTHER_PREDECLARED"


def _text(value: str, label: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise CausalEvidenceError(f"{label} is required")


def _sha(value: str, label: str) -> None:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise CausalEvidenceError(f"{label} must be lowercase SHA-256")


def _finite(value: float, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise CausalEvidenceError(f"{label} must be finite")


@dataclass(frozen=True, slots=True)
class MechanismHypothesis:
    statement: str
    mediator: str
    directional_prediction: str
    falsification_test: str

    def __post_init__(self) -> None:
        for name in ("statement", "mediator", "directional_prediction", "falsification_test"):
            _text(getattr(self, name), name)


@dataclass(frozen=True, slots=True)
class AssociationEvidence:
    cohort_sha256: str
    source_sha256: str
    sample_count: int
    method: str
    effect_estimate: float
    interval_lower: float
    interval_upper: float
    confounders_not_ruled_out: tuple[str, ...]

    def __post_init__(self) -> None:
        _sha(self.cohort_sha256, "cohort_sha256")
        _sha(self.source_sha256, "source_sha256")
        if isinstance(self.sample_count, bool) or not isinstance(self.sample_count, int) or self.sample_count < 1:
            raise CausalEvidenceError("sample_count must be a positive integer")
        _text(self.method, "association method")
        for name in ("effect_estimate", "interval_lower", "interval_upper"):
            _finite(getattr(self, name), name)
        if not self.interval_lower <= self.effect_estimate <= self.interval_upper:
            raise CausalEvidenceError("association interval must contain the estimated effect")
        if not isinstance(self.confounders_not_ruled_out, tuple) or any(
                not isinstance(value, str) or not value.strip() for value in self.confounders_not_ruled_out):
            raise CausalEvidenceError("confounders_not_ruled_out must be explicit strings")


@dataclass(frozen=True, slots=True)
class IdentificationAssessment:
    method: IdentificationMethod
    preregistration_sha256: str | None
    assumptions: tuple[str, ...]
    diagnostics: tuple[str, ...]
    independent_reviewed: bool

    def __post_init__(self) -> None:
        if not isinstance(self.method, IdentificationMethod):
            raise CausalEvidenceError("method must be a declared identification design")
        if self.preregistration_sha256 is not None:
            _sha(self.preregistration_sha256, "preregistration_sha256")
        for name, values in (("assumptions", self.assumptions), ("diagnostics", self.diagnostics)):
            if not isinstance(values, tuple) or any(not isinstance(value, str) or not value.strip()
                                                    for value in values):
                raise CausalEvidenceError(f"{name} must be an explicit tuple of strings")
        if not isinstance(self.independent_reviewed, bool):
            raise CausalEvidenceError("independent_reviewed must be explicit")
        if self.method is IdentificationMethod.NONE and self.independent_reviewed:
            raise CausalEvidenceError("an association-only analysis cannot be independently reviewed as causal identification")


def build_causal_evidence_report(*, hypothesis_id: str,
                                 mechanism: MechanismHypothesis,
                                 association: AssociationEvidence | None,
                                 identification: IdentificationAssessment) -> dict[str, object]:
    """Render evidence tiers; this function never establishes or authorizes a causal claim."""
    _text(hypothesis_id, "hypothesis_id")
    if not isinstance(mechanism, MechanismHypothesis):
        raise CausalEvidenceError("typed mechanism hypothesis is required")
    if association is not None and not isinstance(association, AssociationEvidence):
        raise CausalEvidenceError("association must be typed evidence or None")
    if not isinstance(identification, IdentificationAssessment):
        raise CausalEvidenceError("typed identification assessment is required")
    if association is None:
        evidence_status = "MECHANISM_HYPOTHESIS_ONLY"
    elif identification.method is IdentificationMethod.NONE:
        evidence_status = "OBSERVED_ASSOCIATION_CAUSALITY_UNIDENTIFIED"
    elif not identification.assumptions or not identification.diagnostics or not identification.preregistration_sha256:
        evidence_status = "IDENTIFICATION_DESIGN_INCOMPLETE"
    elif not identification.independent_reviewed:
        evidence_status = "IDENTIFICATION_DESIGN_REQUIRES_INDEPENDENT_REVIEW"
    else:
        evidence_status = "CAUSAL_DESIGN_REVIEWED_NOT_CAUSAL_PROOF"
    association_body: dict[str, object] | None = None
    if association is not None:
        association_body = {
            "cohort_sha256": association.cohort_sha256,
            "source_sha256": association.source_sha256,
            "sample_count": association.sample_count, "method": association.method,
            "effect_estimate": association.effect_estimate,
            "interval": {"lower": association.interval_lower,
                         "upper": association.interval_upper},
            "confounders_not_ruled_out": list(association.confounders_not_ruled_out),
            "causal_interpretation": "ASSOCIATION_ONLY",
        }
    body: dict[str, object] = {
        "schema": "fb.causal-evidence-report.v1", "hypothesis_id": hypothesis_id,
        "evidence_status": evidence_status,
        "proposed_mechanism": {
            "statement": mechanism.statement, "mediator": mechanism.mediator,
            "directional_prediction": mechanism.directional_prediction,
            "falsification_test": mechanism.falsification_test,
            "status": "PROPOSED_NOT_ESTABLISHED",
        },
        "observed_association": association_body,
        "identification_design": {
            "method": identification.method.value,
            "preregistration_sha256": identification.preregistration_sha256,
            "assumptions": list(identification.assumptions),
            "diagnostics": list(identification.diagnostics),
            "independent_reviewed": identification.independent_reviewed,
        },
        "conclusions": {
            "causal_claim_established": False,
            "association_is_mechanism_proof": False,
            "independent_review_is_causal_proof": False,
            "report_authorizes_trading": False,
        },
        "interpretation": (
            "An economic mechanism is a falsifiable explanation. A measured association does not establish that mechanism. "
            "A predeclared identification design and independent review may strengthen evidence, but this report does not prove causality."
        ),
    }
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    return body
