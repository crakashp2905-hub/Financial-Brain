"""Candidate-level rival explanations and corporate-action/adjusted-price audit contract."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class AlternativeExplanationError(ValueError):
    """Alternative explanation or corporate-action evidence is incomplete or inconsistent."""


class AlternativeCategory(StrEnum):
    CORPORATE_ACTION = "CORPORATE_ACTION"
    ADJUSTED_PRICE_ARTIFACT = "ADJUSTED_PRICE_ARTIFACT"
    SURVIVORSHIP = "SURVIVORSHIP"
    LOOKAHEAD_OR_PUBLICATION_LAG = "LOOKAHEAD_OR_PUBLICATION_LAG"
    LIQUIDITY_OR_CAPACITY = "LIQUIDITY_OR_CAPACITY"
    TRANSACTION_COSTS = "TRANSACTION_COSTS"
    MARKET_REGIME = "MARKET_REGIME"
    MULTIPLE_TESTING = "MULTIPLE_TESTING"


class ExplanationDisposition(StrEnum):
    UNTESTED = "UNTESTED"
    REJECTED_BY_EVIDENCE = "REJECTED_BY_EVIDENCE"
    SUPPORTED_BY_EVIDENCE = "SUPPORTED_BY_EVIDENCE"
    INCONCLUSIVE = "INCONCLUSIVE"


class AuditDisposition(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


class CorporateActionCheck(StrEnum):
    ANNOUNCEMENT_AND_PUBLICATION_CLOCK = "ANNOUNCEMENT_AND_PUBLICATION_CLOCK"
    EFFECTIVE_DATE_ALIGNMENT = "EFFECTIVE_DATE_ALIGNMENT"
    POINT_IN_TIME_ADJUSTMENT_FACTOR = "POINT_IN_TIME_ADJUSTMENT_FACTOR"
    RAW_TO_ADJUSTED_PRICE_RECONCILIATION = "RAW_TO_ADJUSTED_PRICE_RECONCILIATION"
    SPLIT_AND_BONUS_RATIO = "SPLIT_AND_BONUS_RATIO"
    DIVIDEND_ADJUSTMENT = "DIVIDEND_ADJUSTMENT"
    RIGHTS_ISSUE_TREATMENT = "RIGHTS_ISSUE_TREATMENT"
    SYMBOL_AND_INSTRUMENT_IDENTITY = "SYMBOL_AND_INSTRUMENT_IDENTITY"
    DUPLICATE_CONFLICTING_OR_MISSING_EVENTS = "DUPLICATE_CONFLICTING_OR_MISSING_EVENTS"
    DELISTING_SUSPENSION_AND_SURVIVORSHIP = "DELISTING_SUSPENSION_AND_SURVIVORSHIP"


def _sha(value: str, name: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise AlternativeExplanationError(f"{name} must be lowercase SHA-256")


def _aware(value: datetime, name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise AlternativeExplanationError(f"{name} must be timezone-aware")


@dataclass(frozen=True, slots=True)
class AlternativeExplanation:
    alternative_id: str
    category: AlternativeCategory
    explanation: str
    falsification_test: str
    protocol_sha256: str
    disposition: ExplanationDisposition = ExplanationDisposition.UNTESTED
    evidence_sha256: str | None = None
    observations: int = 0

    def __post_init__(self) -> None:
        for value, name in ((self.alternative_id, "alternative ID"),
                            (self.explanation, "alternative explanation"),
                            (self.falsification_test, "falsification test")):
            if not isinstance(value, str) or not value.strip():
                raise AlternativeExplanationError(f"{name} is required")
        if not isinstance(self.category, AlternativeCategory):
            raise AlternativeExplanationError("alternative category must be canonical")
        if not isinstance(self.disposition, ExplanationDisposition):
            raise AlternativeExplanationError("alternative disposition must be typed")
        _sha(self.protocol_sha256, "alternative test protocol hash")
        if type(self.observations) is not int or self.observations < 0:
            raise AlternativeExplanationError("alternative observation count must be non-negative")
        if self.disposition is ExplanationDisposition.UNTESTED:
            if self.evidence_sha256 is not None or self.observations != 0:
                raise AlternativeExplanationError("untested explanations cannot carry test evidence")
        else:
            if self.evidence_sha256 is None:
                raise AlternativeExplanationError("tested alternatives require an evidence hash")
            _sha(self.evidence_sha256, "alternative evidence hash")
            if self.disposition in (ExplanationDisposition.REJECTED_BY_EVIDENCE,
                                     ExplanationDisposition.SUPPORTED_BY_EVIDENCE) and self.observations < 3:
                raise AlternativeExplanationError("evidence disposition requires at least three observations")


@dataclass(frozen=True, slots=True)
class CandidateAlternativePlan:
    candidate_sha256: str
    alternatives: tuple[AlternativeExplanation, ...]

    def __post_init__(self) -> None:
        _sha(self.candidate_sha256, "candidate hash")
        if (not isinstance(self.alternatives, tuple) or len(self.alternatives) < 2
                or any(not isinstance(row, AlternativeExplanation) for row in self.alternatives)):
            raise AlternativeExplanationError("candidate must declare at least two typed alternatives")
        if len({row.alternative_id for row in self.alternatives}) != len(self.alternatives):
            raise AlternativeExplanationError("alternative IDs must be unique")
        categories = {row.category for row in self.alternatives}
        required = {AlternativeCategory.CORPORATE_ACTION, AlternativeCategory.ADJUSTED_PRICE_ARTIFACT}
        if not required.issubset(categories):
            raise AlternativeExplanationError("candidate alternatives must include corporate-action and adjusted-price explanations")

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.strategy_alternative_explanations.v1",
            "candidate_sha256": self.candidate_sha256,
            "alternatives": [{
                "alternative_id": row.alternative_id, "category": row.category.value,
                "explanation": row.explanation, "falsification_test": row.falsification_test,
                "protocol_sha256": row.protocol_sha256, "disposition": row.disposition.value,
                "evidence_sha256": row.evidence_sha256, "observations": row.observations,
            } for row in self.alternatives],
        }

    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class CorporateActionAuditEvidence:
    check: CorporateActionCheck
    disposition: AuditDisposition
    evidence_sha256: str
    observation_count: int
    as_of: datetime
    source_available_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.check, CorporateActionCheck) or not isinstance(self.disposition, AuditDisposition):
            raise AlternativeExplanationError("corporate-action check and disposition must be typed")
        _sha(self.evidence_sha256, "corporate-action audit evidence hash")
        if type(self.observation_count) is not int or self.observation_count <= 0:
            raise AlternativeExplanationError("corporate-action audit evidence needs positive coverage")
        _aware(self.as_of, "audit as_of")
        _aware(self.source_available_at, "audit source availability")
        if self.source_available_at > self.as_of:
            raise AlternativeExplanationError("corporate-action evidence was unavailable at the audit cutoff")


@dataclass(frozen=True, slots=True)
class CorporateActionPriceAudit:
    instrument_universe_sha256: str
    raw_price_manifest_sha256: str
    adjusted_price_manifest_sha256: str
    corporate_action_manifest_sha256: str
    as_of: datetime
    checks: tuple[CorporateActionAuditEvidence, ...]

    def __post_init__(self) -> None:
        for value, name in ((self.instrument_universe_sha256, "instrument universe hash"),
                            (self.raw_price_manifest_sha256, "raw price manifest hash"),
                            (self.adjusted_price_manifest_sha256, "adjusted price manifest hash"),
                            (self.corporate_action_manifest_sha256, "corporate action manifest hash")):
            _sha(value, name)
        _aware(self.as_of, "audit as_of")
        if not isinstance(self.checks, tuple) or any(not isinstance(row, CorporateActionAuditEvidence)
                                                     for row in self.checks):
            raise AlternativeExplanationError("corporate-action audit checks must be typed")
        if len({row.check for row in self.checks}) != len(self.checks):
            raise AlternativeExplanationError("corporate-action audit checks must be unique")
        if any(row.as_of != self.as_of for row in self.checks):
            raise AlternativeExplanationError("corporate-action audit checks must share the exact cutoff")

    @property
    def missing_checks(self) -> tuple[CorporateActionCheck, ...]:
        present = {row.check for row in self.checks}
        return tuple(check for check in CorporateActionCheck if check not in present)

    @property
    def passed(self) -> bool:
        return not self.missing_checks and all(row.disposition is AuditDisposition.PASS for row in self.checks)

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.corporate_action_price_audit.v1",
            "instrument_universe_sha256": self.instrument_universe_sha256,
            "raw_price_manifest_sha256": self.raw_price_manifest_sha256,
            "adjusted_price_manifest_sha256": self.adjusted_price_manifest_sha256,
            "corporate_action_manifest_sha256": self.corporate_action_manifest_sha256,
            "as_of": self.as_of.isoformat(), "passed": self.passed,
            "missing_checks": [row.value for row in self.missing_checks],
            "checks": [{"check": row.check.value, "disposition": row.disposition.value,
                        "evidence_sha256": row.evidence_sha256,
                        "observation_count": row.observation_count,
                        "source_available_at": row.source_available_at.isoformat()}
                       for row in self.checks],
        }

    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest()


__all__ = ["AlternativeCategory", "AlternativeExplanation", "AlternativeExplanationError",
           "AuditDisposition", "CandidateAlternativePlan", "CorporateActionAuditEvidence",
           "CorporateActionCheck", "CorporateActionPriceAudit", "ExplanationDisposition"]
