"""Typed research idea proposal, evidence availability, capacity and falsification contract."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from financial_brain.research.strategy_grammar import EconomicHypothesisCategory, StrategyGrammar
from financial_brain.research.strategy_source_families import resolve_source_family


class IdeaProposalError(ValueError):
    """Idea proposal is incomplete, inconsistent with its DSL hypothesis, or invalid."""


class AvailabilityStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    UNVERIFIED = "UNVERIFIED"
    UNAVAILABLE = "UNAVAILABLE"


class AvailabilityClock(StrEnum):
    EXCHANGE_EVENT_TIME = "EXCHANGE_EVENT_TIME"
    BAR_END_TIME = "BAR_END_TIME"
    PUBLICATION_TIME = "PUBLICATION_TIME"
    VENDOR_RECEIPT_TIME = "VENDOR_RECEIPT_TIME"


class ResearchDesk(StrEnum):
    INTRADAY = "INTRADAY"
    SWING = "SWING"
    OPTIONS = "OPTIONS"
    EVENTS = "EVENTS"
    ETF = "ETF"
    PORTFOLIO = "PORTFOLIO"


class FalsificationComparison(StrEnum):
    LT = "LT"
    LTE = "LTE"
    GT = "GT"
    GTE = "GTE"


class ProposalMaterialKind(StrEnum):
    SELF_GENERATED_CANDIDATE = "SELF_GENERATED_CANDIDATE"
    LITERATURE_NOTE = "LITERATURE_NOTE"


@dataclass(frozen=True, slots=True)
class ProposalMaterial:
    """A hash-bound input to idea formation, explicitly barred from return-evidence use."""

    material_id: str
    kind: ProposalMaterialKind
    content_sha256: str
    citation: str | None = None

    def __post_init__(self) -> None:
        _text(self.material_id, "proposal material ID")
        if not isinstance(self.kind, ProposalMaterialKind):
            raise IdeaProposalError("proposal material kind must be typed")
        _sha(self.content_sha256, "proposal material content hash")
        if self.kind is ProposalMaterialKind.LITERATURE_NOTE:
            _text(self.citation or "", "literature-note citation")
        elif self.citation is not None and (not isinstance(self.citation, str) or not self.citation.strip()):
            raise IdeaProposalError("candidate citation must be omitted or non-empty")

    def body(self) -> dict[str, str | None]:
        return {
            "material_id": self.material_id,
            "kind": self.kind.value,
            "content_sha256": self.content_sha256,
            "citation": self.citation,
            "evidence_role": "PROPOSAL_ONLY",
        }


def _sha(value: str, field: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)):
        raise IdeaProposalError(f"{field} must be a lowercase SHA-256")


def _text(value: str, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise IdeaProposalError(f"{field} is required")


def _finite(value: float, field: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise IdeaProposalError(f"{field} must be finite")


@dataclass(frozen=True, slots=True)
class FeatureAvailability:
    feature_id: str
    source_family: str
    frequency: str
    availability_status: AvailabilityStatus
    availability_clock: AvailabilityClock
    expected_lag_seconds: float
    maximum_staleness_seconds: float
    source_catalog_sha256: str

    def __post_init__(self) -> None:
        for value, field in ((self.feature_id, "feature ID"), (self.source_family, "source family"),
                             (self.frequency, "feature frequency")):
            _text(value, field)
        if not isinstance(self.availability_status, AvailabilityStatus):
            raise IdeaProposalError("feature availability status must be typed")
        if not isinstance(self.availability_clock, AvailabilityClock):
            raise IdeaProposalError("feature availability clock must be typed")
        _finite(self.expected_lag_seconds, "expected feature lag")
        _finite(self.maximum_staleness_seconds, "maximum feature staleness")
        if self.expected_lag_seconds < 0 or self.maximum_staleness_seconds < 0:
            raise IdeaProposalError("feature lag and staleness must be non-negative")
        _sha(self.source_catalog_sha256, "feature source catalogue hash")

    def body(self) -> dict[str, object]:
        return {
            "feature_id": self.feature_id, "source_family": self.source_family,
            "frequency": self.frequency, "availability_status": self.availability_status.value,
            "availability_clock": self.availability_clock.value,
            "expected_lag_seconds": self.expected_lag_seconds,
            "maximum_staleness_seconds": self.maximum_staleness_seconds,
            "source_catalog_sha256": self.source_catalog_sha256,
        }


@dataclass(frozen=True, slots=True)
class CapacityEstimate:
    maximum_notional_inr: float
    expected_daily_participation: float
    forecast_horizon_bars: int
    basis: str
    source_sha256: str

    def __post_init__(self) -> None:
        _finite(self.maximum_notional_inr, "capacity notional")
        _finite(self.expected_daily_participation, "capacity participation")
        if self.maximum_notional_inr <= 0:
            raise IdeaProposalError("estimated capacity notional must be positive")
        if not 0 < self.expected_daily_participation <= 1:
            raise IdeaProposalError("estimated capacity participation must be in (0, 1]")
        if type(self.forecast_horizon_bars) is not int or self.forecast_horizon_bars <= 0:
            raise IdeaProposalError("capacity horizon must be a positive integer")
        _text(self.basis, "capacity estimate basis")
        _sha(self.source_sha256, "capacity evidence hash")

    def body(self) -> dict[str, object]:
        return {
            "maximum_notional_inr": self.maximum_notional_inr,
            "expected_daily_participation": self.expected_daily_participation,
            "forecast_horizon_bars": self.forecast_horizon_bars,
            "basis": self.basis,
            "source_sha256": self.source_sha256,
        }


@dataclass(frozen=True, slots=True)
class FalsificationPlan:
    statement: str
    outcome_metric: str
    comparison: FalsificationComparison
    threshold: float
    minimum_observations: int
    net_of_costs: bool
    evaluation_protocol_sha256: str

    def __post_init__(self) -> None:
        _text(self.statement, "falsification statement")
        _text(self.outcome_metric, "falsification outcome metric")
        if not isinstance(self.comparison, FalsificationComparison):
            raise IdeaProposalError("falsification comparison must be typed")
        _finite(self.threshold, "falsification threshold")
        if type(self.minimum_observations) is not int or self.minimum_observations <= 0:
            raise IdeaProposalError("falsification minimum observations must be positive")
        if type(self.net_of_costs) is not bool or not self.net_of_costs:
            raise IdeaProposalError("falsification must evaluate outcomes net of declared costs")
        _sha(self.evaluation_protocol_sha256, "falsification evaluation protocol hash")

    def body(self) -> dict[str, object]:
        return {
            "statement": self.statement, "outcome_metric": self.outcome_metric,
            "comparison": self.comparison.value, "threshold": self.threshold,
            "minimum_observations": self.minimum_observations,
            "net_of_costs": self.net_of_costs,
            "evaluation_protocol_sha256": self.evaluation_protocol_sha256,
        }


@dataclass(frozen=True, slots=True)
class IdeaProposal:
    proposal_id: str
    hypothesis_id: str
    mechanism: str
    anticipated_return_source: EconomicHypothesisCategory
    feature_availability: tuple[FeatureAvailability, ...]
    estimated_capacity: CapacityEstimate
    relevant_desk: ResearchDesk
    proposed_falsification: FalsificationPlan
    created_at: datetime
    proposal_materials: tuple[ProposalMaterial, ...]

    def __post_init__(self) -> None:
        _text(self.proposal_id, "proposal ID")
        _text(self.hypothesis_id, "hypothesis ID")
        _text(self.mechanism, "economic mechanism")
        if not isinstance(self.anticipated_return_source, EconomicHypothesisCategory):
            raise IdeaProposalError("anticipated return source must be a typed economic category")
        if (not isinstance(self.feature_availability, tuple) or not self.feature_availability
                or any(not isinstance(row, FeatureAvailability) for row in self.feature_availability)):
            raise IdeaProposalError("proposal must declare typed feature availability")
        if len({row.feature_id for row in self.feature_availability}) != len(self.feature_availability):
            raise IdeaProposalError("proposal feature availability IDs must be unique")
        if not isinstance(self.estimated_capacity, CapacityEstimate):
            raise IdeaProposalError("proposal requires an explicit capacity estimate")
        if not isinstance(self.relevant_desk, ResearchDesk):
            raise IdeaProposalError("proposal must declare its relevant research desk")
        if not isinstance(self.proposed_falsification, FalsificationPlan):
            raise IdeaProposalError("proposal requires a typed falsification plan")
        if (not isinstance(self.created_at, datetime) or self.created_at.tzinfo is None
                or self.created_at.utcoffset() is None):
            raise IdeaProposalError("proposal creation time must be timezone-aware")
        if (not isinstance(self.proposal_materials, tuple) or not self.proposal_materials
                or any(not isinstance(row, ProposalMaterial) for row in self.proposal_materials)):
            raise IdeaProposalError("candidate and literature inputs must be typed proposal-only materials")
        if len({row.material_id for row in self.proposal_materials}) != len(self.proposal_materials):
            raise IdeaProposalError("proposal material IDs must be unique")
        candidates = [row for row in self.proposal_materials
                      if row.kind is ProposalMaterialKind.SELF_GENERATED_CANDIDATE]
        if len(candidates) != 1:
            raise IdeaProposalError("idea proposal requires exactly one self-generated candidate material")

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.strategy_idea_proposal.v2",
            "proposal_id": self.proposal_id,
            "hypothesis_id": self.hypothesis_id,
            "mechanism": self.mechanism,
            "anticipated_return_source": self.anticipated_return_source.value,
            "feature_availability": [row.body() for row in self.feature_availability],
            "estimated_capacity": self.estimated_capacity.body(),
            "relevant_desk": self.relevant_desk.value,
            "proposed_falsification": self.proposed_falsification.body(),
            "proposal_materials": [row.body() for row in self.proposal_materials],
            "return_evidence": "NOT_PROVIDED_BY_PROPOSAL_MATERIALS",
            "created_at": self.created_at.isoformat(),
        }

    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()


def validate_idea_proposal(proposal: IdeaProposal, grammar: StrategyGrammar) -> None:
    """Require DSL consistency and a registered source family for every declared input."""
    if not isinstance(proposal, IdeaProposal) or not isinstance(grammar, StrategyGrammar):
        raise IdeaProposalError("proposal validation requires typed idea and strategy grammar")
    hypothesis = next((row for row in grammar.economic_hypotheses
                       if row.hypothesis_id == grammar.candidate_hypothesis_id), None)
    if hypothesis is None or proposal.hypothesis_id != grammar.candidate_hypothesis_id:
        raise IdeaProposalError("idea proposal must target the DSL primary economic hypothesis")
    if proposal.anticipated_return_source is not hypothesis.category:
        raise IdeaProposalError("anticipated return source differs from the DSL economic category")
    if proposal.mechanism != hypothesis.mechanism_statement:
        raise IdeaProposalError("proposal mechanism differs from the DSL hypothesis")
    if proposal.proposed_falsification.statement != hypothesis.falsifying_test:
        raise IdeaProposalError("proposal falsification differs from the DSL hypothesis")
    transform_outputs = {row.output_id for row in grammar.feature_transforms}
    required_inputs = {row.source_feature for row in grammar.feature_transforms
                       if row.source_feature not in transform_outputs}
    declared = {row.feature_id for row in proposal.feature_availability}
    if not required_inputs.issubset(declared):
        raise IdeaProposalError("proposal omits availability for a raw DSL feature input")
    try:
        for feature in proposal.feature_availability:
            resolve_source_family(feature.source_family)
    except ValueError as exc:
        raise IdeaProposalError(f"proposal has unregistered feature source family: {exc}") from exc
    if proposal.estimated_capacity.forecast_horizon_bars != grammar.forecast_horizon_bars:
        raise IdeaProposalError("capacity estimate horizon differs from the DSL forecast horizon")
    candidate_material = next(row for row in proposal.proposal_materials
                              if row.kind is ProposalMaterialKind.SELF_GENERATED_CANDIDATE)
    if candidate_material.content_sha256 != grammar.sha256():
        raise IdeaProposalError("self-generated candidate material hash differs from the DSL candidate")


def validate_proposal_only_materials(body: object) -> None:
    """Fail closed if a persisted proposal reclassifies idea material as return evidence."""
    if not isinstance(body, dict) or body.get("schema") != "fb.strategy_idea_proposal.v2":
        raise IdeaProposalError("persisted candidate idea proposal schema is unsupported")
    if body.get("return_evidence") != "NOT_PROVIDED_BY_PROPOSAL_MATERIALS":
        raise IdeaProposalError("proposal materials cannot provide evidence that returns exist")
    materials = body.get("proposal_materials")
    if not isinstance(materials, list) or not materials:
        raise IdeaProposalError("persisted idea proposal has no proposal-only materials")
    for material in materials:
        if not isinstance(material, dict) or material.get("evidence_role") != "PROPOSAL_ONLY":
            raise IdeaProposalError("self-generated candidates and literature notes are proposal-only")


__all__ = [
    "AvailabilityClock", "AvailabilityStatus", "CapacityEstimate", "FeatureAvailability",
    "FalsificationComparison", "FalsificationPlan", "IdeaProposal", "IdeaProposalError",
    "ProposalMaterial", "ProposalMaterialKind", "ResearchDesk", "validate_idea_proposal",
    "validate_proposal_only_materials",
]
