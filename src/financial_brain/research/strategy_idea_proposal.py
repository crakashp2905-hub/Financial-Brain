"""Typed research idea proposal, evidence availability, capacity and falsification contract."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from financial_brain.research.strategy_grammar import EconomicHypothesisCategory, StrategyGrammar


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

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.strategy_idea_proposal.v1",
            "proposal_id": self.proposal_id,
            "hypothesis_id": self.hypothesis_id,
            "mechanism": self.mechanism,
            "anticipated_return_source": self.anticipated_return_source.value,
            "feature_availability": [row.body() for row in self.feature_availability],
            "estimated_capacity": self.estimated_capacity.body(),
            "relevant_desk": self.relevant_desk.value,
            "proposed_falsification": self.proposed_falsification.body(),
            "created_at": self.created_at.isoformat(),
        }

    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()


def validate_idea_proposal(proposal: IdeaProposal, grammar: StrategyGrammar) -> None:
    """Require the idea's mechanism, return source and falsifier to agree with the typed DSL."""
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
    if proposal.estimated_capacity.forecast_horizon_bars != grammar.forecast_horizon_bars:
        raise IdeaProposalError("capacity estimate horizon differs from the DSL forecast horizon")


__all__ = [
    "AvailabilityClock", "AvailabilityStatus", "CapacityEstimate", "FeatureAvailability",
    "FalsificationComparison", "FalsificationPlan", "IdeaProposal", "IdeaProposalError",
    "ResearchDesk", "validate_idea_proposal",
]
