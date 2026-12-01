"""Machine-readable testability audit for market hypotheses and natural experiments."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from financial_brain.research.strategy_grammar import StrategyGrammar
from financial_brain.research.strategy_identity import semantic_strategy_sha256


class HypothesisAuditError(ValueError):
    """Hypothesis testability specification or source catalogue is invalid."""


class TestabilityStatus(StrEnum):
    TESTABLE = "TESTABLE"
    NOT_TESTABLE = "NOT_TESTABLE"


class TestabilityReason(StrEnum):
    MISSING_MARKET_DATA = "MISSING_MARKET_DATA"
    MISSING_REQUIRED_FIELDS = "MISSING_REQUIRED_FIELDS"
    REQUIRED_FREQUENCY_UNAVAILABLE = "REQUIRED_FREQUENCY_UNAVAILABLE"
    REQUIRED_PERIOD_UNAVAILABLE = "REQUIRED_PERIOD_UNAVAILABLE"
    DATA_COVERAGE_BELOW_MINIMUM = "DATA_COVERAGE_BELOW_MINIMUM"
    POINT_IN_TIME_UNVERIFIED = "POINT_IN_TIME_UNVERIFIED"
    NATURAL_EXPERIMENT_NOT_FOUND = "NATURAL_EXPERIMENT_NOT_FOUND"
    NATURAL_EXPERIMENT_IDENTIFICATION_INCOMPLETE = "NATURAL_EXPERIMENT_IDENTIFICATION_INCOMPLETE"


def _sha(value: str, field: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)):
        raise HypothesisAuditError(f"{field} must be a lowercase SHA-256")


def _coverage(value: float, field: str) -> None:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or not 0 <= value <= 1):
        raise HypothesisAuditError(f"{field} must be finite and in [0, 1]")


@dataclass(frozen=True, slots=True)
class RequiredMarketData:
    requirement_id: str
    market: str
    source_family: str
    fields: tuple[str, ...]
    frequency: str
    period_start: date
    period_end: date
    minimum_coverage: float

    def __post_init__(self) -> None:
        for value, field in ((self.requirement_id, "requirement ID"), (self.market, "market"),
                             (self.source_family, "source family"), (self.frequency, "frequency")):
            if not isinstance(value, str) or not value.strip():
                raise HypothesisAuditError(f"{field} is required")
        if not isinstance(self.fields, tuple) or not self.fields or any(
            not isinstance(value, str) or not value.strip() for value in self.fields
        ) or len(self.fields) != len(set(self.fields)):
            raise HypothesisAuditError("required market-data fields must be a unique non-empty tuple")
        if type(self.period_start) is not date or type(self.period_end) is not date or self.period_end < self.period_start:
            raise HypothesisAuditError("required data period must be an ordered date range")
        _coverage(self.minimum_coverage, "minimum data coverage")


@dataclass(frozen=True, slots=True)
class HypothesisTestabilitySpec:
    hypothesis_id: str
    market: str
    required_data: tuple[RequiredMarketData, ...]
    requires_natural_experiment: bool
    natural_experiment_family: str | None = None
    natural_experiment_period_start: date | None = None
    natural_experiment_period_end: date | None = None
    minimum_experiment_events: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.hypothesis_id, str) or not self.hypothesis_id.strip():
            raise HypothesisAuditError("hypothesis ID is required")
        if not isinstance(self.market, str) or not self.market.strip():
            raise HypothesisAuditError("hypothesis market is required")
        if not isinstance(self.required_data, tuple) or any(
            not isinstance(row, RequiredMarketData) for row in self.required_data
        ):
            raise HypothesisAuditError("required market data must be typed")
        if len({row.requirement_id for row in self.required_data}) != len(self.required_data):
            raise HypothesisAuditError("required market-data IDs must be unique")
        if any(row.market != self.market for row in self.required_data):
            raise HypothesisAuditError("every required data source must match the hypothesis market")
        if type(self.requires_natural_experiment) is not bool:
            raise HypothesisAuditError("natural experiment requirement must be explicit")
        if self.requires_natural_experiment:
            if (not isinstance(self.natural_experiment_family, str)
                    or not self.natural_experiment_family.strip()
                    or type(self.natural_experiment_period_start) is not date
                    or type(self.natural_experiment_period_end) is not date
                    or self.natural_experiment_period_end < self.natural_experiment_period_start
                    or type(self.minimum_experiment_events) is not int
                    or self.minimum_experiment_events <= 0):
                raise HypothesisAuditError("required natural experiment needs family, period and positive event count")
        elif any(value is not None for value in (
            self.natural_experiment_family, self.natural_experiment_period_start,
            self.natural_experiment_period_end,
        )) or self.minimum_experiment_events != 0:
            raise HypothesisAuditError("unused natural-experiment fields must be empty")
        if not self.required_data and not self.requires_natural_experiment:
            raise HypothesisAuditError("testability audit requires data or a natural-experiment requirement")

    def body(self) -> dict[str, object]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "market": self.market,
            "required_data": [
                {
                    "requirement_id": row.requirement_id, "market": row.market,
                    "source_family": row.source_family, "fields": list(row.fields),
                    "frequency": row.frequency, "period_start": row.period_start.isoformat(),
                    "period_end": row.period_end.isoformat(), "minimum_coverage": row.minimum_coverage,
                }
                for row in self.required_data
            ],
            "requires_natural_experiment": self.requires_natural_experiment,
            "natural_experiment_family": self.natural_experiment_family,
            "natural_experiment_period_start": (
                self.natural_experiment_period_start.isoformat() if self.natural_experiment_period_start else None
            ),
            "natural_experiment_period_end": (
                self.natural_experiment_period_end.isoformat() if self.natural_experiment_period_end else None
            ),
            "minimum_experiment_events": self.minimum_experiment_events,
        }


@dataclass(frozen=True, slots=True)
class MarketDataAssetEvidence:
    asset_id: str
    market: str
    source_family: str
    fields: tuple[str, ...]
    frequency: str
    period_start: date
    period_end: date
    coverage: float
    source_manifest_sha256: str
    point_in_time_verified: bool

    def __post_init__(self) -> None:
        if not all(isinstance(value, str) and value.strip() for value in (
            self.asset_id, self.market, self.source_family, self.frequency,
        )):
            raise HypothesisAuditError("market data evidence identity/scope fields are required")
        if not isinstance(self.fields, tuple) or not self.fields or any(
            not isinstance(value, str) or not value.strip() for value in self.fields
        ):
            raise HypothesisAuditError("market data evidence fields must be non-empty")
        if type(self.period_start) is not date or type(self.period_end) is not date or self.period_end < self.period_start:
            raise HypothesisAuditError("market data evidence period must be an ordered date range")
        _coverage(self.coverage, "observed data coverage")
        _sha(self.source_manifest_sha256, "data source manifest hash")
        if type(self.point_in_time_verified) is not bool:
            raise HypothesisAuditError("point-in-time evidence status must be explicit")

    def body(self) -> dict[str, object]:
        return {
            "asset_id": self.asset_id, "market": self.market, "source_family": self.source_family,
            "fields": sorted(self.fields), "frequency": self.frequency,
            "period_start": self.period_start.isoformat(), "period_end": self.period_end.isoformat(),
            "coverage": self.coverage, "source_manifest_sha256": self.source_manifest_sha256,
            "point_in_time_verified": self.point_in_time_verified,
        }


@dataclass(frozen=True, slots=True)
class NaturalExperimentEvidence:
    experiment_id: str
    family: str
    market: str
    period_start: date
    period_end: date
    event_count: int
    source_manifest_sha256: str
    assignment_mechanism_documented: bool
    balance_test_passed: bool
    exclusion_restriction_justified: bool

    def __post_init__(self) -> None:
        if not all(isinstance(value, str) and value.strip() for value in (
            self.experiment_id, self.family, self.market,
        )):
            raise HypothesisAuditError("natural-experiment identity and scope are required")
        if type(self.period_start) is not date or type(self.period_end) is not date or self.period_end < self.period_start:
            raise HypothesisAuditError("natural-experiment evidence period must be ordered")
        if type(self.event_count) is not int or self.event_count < 0:
            raise HypothesisAuditError("natural-experiment event count must be non-negative")
        _sha(self.source_manifest_sha256, "natural-experiment source manifest hash")
        if any(type(value) is not bool for value in (
            self.assignment_mechanism_documented, self.balance_test_passed,
            self.exclusion_restriction_justified,
        )):
            raise HypothesisAuditError("natural-experiment identification checks must be explicit booleans")

    def body(self) -> dict[str, object]:
        return {
            "experiment_id": self.experiment_id, "family": self.family, "market": self.market,
            "period_start": self.period_start.isoformat(), "period_end": self.period_end.isoformat(),
            "event_count": self.event_count, "source_manifest_sha256": self.source_manifest_sha256,
            "assignment_mechanism_documented": self.assignment_mechanism_documented,
            "balance_test_passed": self.balance_test_passed,
            "exclusion_restriction_justified": self.exclusion_restriction_justified,
        }


@dataclass(frozen=True, slots=True)
class TestabilityFinding:
    requirement_id: str
    reason: TestabilityReason
    detail: str


@dataclass(frozen=True, slots=True)
class HypothesisTestabilityReport:
    semantic_trial_sha256: str
    dataset_manifest_sha256: str
    specification: HypothesisTestabilitySpec
    status: TestabilityStatus
    findings: tuple[TestabilityFinding, ...]
    matched_data_asset_ids: tuple[str, ...]
    matched_experiment_ids: tuple[str, ...]
    evidence_sha256: tuple[str, ...]
    report_sha256: str

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.hypothesis_testability_report.v1",
            "semantic_trial_sha256": self.semantic_trial_sha256,
            "dataset_manifest_sha256": self.dataset_manifest_sha256,
            "specification": self.specification.body(),
            "status": self.status.value,
            "findings": [
                {"requirement_id": row.requirement_id, "reason": row.reason.value, "detail": row.detail}
                for row in self.findings
            ],
            "matched_data_asset_ids": list(self.matched_data_asset_ids),
            "matched_experiment_ids": list(self.matched_experiment_ids),
            "evidence_sha256": list(self.evidence_sha256),
        }

    def verify_hash(self) -> bool:
        digest = hashlib.sha256(json.dumps(self.body(), sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()
        return digest == self.report_sha256


def audit_hypothesis_testability(
    grammar: StrategyGrammar,
    specification: HypothesisTestabilitySpec,
    *,
    dataset_manifest_sha256: str,
    data_assets: tuple[MarketDataAssetEvidence, ...],
    natural_experiments: tuple[NaturalExperimentEvidence, ...] = (),
) -> HypothesisTestabilityReport:
    """Return NOT_TESTABLE if any declared evidence, coverage or identification need is absent."""
    if not isinstance(grammar, StrategyGrammar) or not isinstance(specification, HypothesisTestabilitySpec):
        raise HypothesisAuditError("hypothesis audit requires a typed DSL and testability specification")
    _sha(dataset_manifest_sha256, "dataset manifest hash")
    if specification.hypothesis_id not in {row.hypothesis_id for row in grammar.economic_hypotheses}:
        raise HypothesisAuditError("testability specification hypothesis is absent from the strategy DSL")
    if not isinstance(data_assets, tuple) or any(not isinstance(row, MarketDataAssetEvidence) for row in data_assets):
        raise HypothesisAuditError("market data catalogue must contain typed evidence")
    if not isinstance(natural_experiments, tuple) or any(
        not isinstance(row, NaturalExperimentEvidence) for row in natural_experiments
    ):
        raise HypothesisAuditError("natural-experiment catalogue must contain typed evidence")
    if len({row.asset_id for row in data_assets}) != len(data_assets):
        raise HypothesisAuditError("market data asset IDs must be unique")
    if len({row.experiment_id for row in natural_experiments}) != len(natural_experiments):
        raise HypothesisAuditError("natural experiment IDs must be unique")

    findings: list[TestabilityFinding] = []
    matched_assets: set[str] = set()
    matched_experiments: set[str] = set()
    evidence_hashes: set[str] = set()
    for required in specification.required_data:
        base = [row for row in data_assets if row.market == required.market
                and row.source_family == required.source_family]
        if not base:
            findings.append(TestabilityFinding(required.requirement_id, TestabilityReason.MISSING_MARKET_DATA,
                                               "No registered asset matches the required market and source family."))
            continue
        candidates = [row for row in base if set(required.fields).issubset(row.fields)]
        if not candidates:
            findings.append(TestabilityFinding(required.requirement_id, TestabilityReason.MISSING_REQUIRED_FIELDS,
                                               "Registered assets do not contain every required field."))
            continue
        candidates = [row for row in candidates if row.frequency == required.frequency]
        if not candidates:
            findings.append(TestabilityFinding(required.requirement_id, TestabilityReason.REQUIRED_FREQUENCY_UNAVAILABLE,
                                               "Required sampling frequency is absent."))
            continue
        candidates = [row for row in candidates if row.period_start <= required.period_start
                      and row.period_end >= required.period_end]
        if not candidates:
            findings.append(TestabilityFinding(required.requirement_id, TestabilityReason.REQUIRED_PERIOD_UNAVAILABLE,
                                               "No asset covers the complete required observation period."))
            continue
        candidates = [row for row in candidates if row.coverage >= required.minimum_coverage]
        if not candidates:
            findings.append(TestabilityFinding(required.requirement_id, TestabilityReason.DATA_COVERAGE_BELOW_MINIMUM,
                                               "Coverage is below the preregistered minimum."))
            continue
        candidates = [row for row in candidates if row.point_in_time_verified]
        if not candidates:
            findings.append(TestabilityFinding(required.requirement_id, TestabilityReason.POINT_IN_TIME_UNVERIFIED,
                                               "Point-in-time availability is not verified."))
            continue
        selected = min(candidates, key=lambda row: row.asset_id)
        matched_assets.add(selected.asset_id)
        evidence_hashes.add(selected.source_manifest_sha256)

    if specification.requires_natural_experiment:
        family = specification.natural_experiment_family
        period_start = specification.natural_experiment_period_start
        period_end = specification.natural_experiment_period_end
        assert family is not None and period_start is not None and period_end is not None
        experiment_candidates = [row for row in natural_experiments
                                 if row.family == family and row.market == specification.market]
        if not experiment_candidates:
            findings.append(TestabilityFinding("natural_experiment", TestabilityReason.NATURAL_EXPERIMENT_NOT_FOUND,
                                               "No registered natural experiment matches the required family and market."))
        else:
            matching_period = [row for row in experiment_candidates
                               if row.period_start <= period_start
                               and row.period_end >= period_end
                               and row.event_count >= specification.minimum_experiment_events]
            if not matching_period:
                findings.append(TestabilityFinding("natural_experiment", TestabilityReason.NATURAL_EXPERIMENT_NOT_FOUND,
                                                   "No experiment covers the required period and minimum event count."))
            else:
                identified = [row for row in matching_period if row.assignment_mechanism_documented
                              and row.balance_test_passed and row.exclusion_restriction_justified]
                if not identified:
                    findings.append(TestabilityFinding(
                        "natural_experiment", TestabilityReason.NATURAL_EXPERIMENT_IDENTIFICATION_INCOMPLETE,
                        "Assignment, balance or exclusion-restriction evidence is incomplete.",
                    ))
                else:
                    selected_experiment = min(identified, key=lambda row: row.experiment_id)
                    matched_experiments.add(selected_experiment.experiment_id)
                    evidence_hashes.add(selected_experiment.source_manifest_sha256)

    status = TestabilityStatus.NOT_TESTABLE if findings else TestabilityStatus.TESTABLE
    draft = HypothesisTestabilityReport(
        semantic_strategy_sha256(grammar), dataset_manifest_sha256, specification, status,
        tuple(findings), tuple(sorted(matched_assets)), tuple(sorted(matched_experiments)),
        tuple(sorted(evidence_hashes)), "",
    )
    digest = hashlib.sha256(json.dumps(draft.body(), sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return HypothesisTestabilityReport(
        draft.semantic_trial_sha256, draft.dataset_manifest_sha256, draft.specification, draft.status,
        draft.findings, draft.matched_data_asset_ids, draft.matched_experiment_ids,
        draft.evidence_sha256, digest,
    )


__all__ = [
    "HypothesisAuditError", "HypothesisTestabilityReport", "HypothesisTestabilitySpec",
    "MarketDataAssetEvidence", "NaturalExperimentEvidence", "RequiredMarketData",
    "TestabilityFinding", "TestabilityReason", "TestabilityStatus", "audit_hypothesis_testability",
]
