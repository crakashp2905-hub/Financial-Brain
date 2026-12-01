"""Probability-weighted execution outcomes for research and paper simulation.

This contract represents uncertainty in modeled fills. It never asserts that a
simulated fill occurred at a broker; observed/calibrated input provenance is kept
separate from the output's explicitly simulated execution status.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum


class ExecutionDistributionError(ValueError):
    """Malformed or misleading execution distribution."""


class ScenarioProvenance(StrEnum):
    SYNTHETIC_STRESS = "SYNTHETIC_STRESS"
    OBSERVED_MARKET_INPUTS = "OBSERVED_MARKET_INPUTS"
    CALIBRATED_PAPER_HISTORY = "CALIBRATED_PAPER_HISTORY"


@dataclass(frozen=True, slots=True)
class ExecutionOutcome:
    """One mutually exclusive outcome in the declared execution distribution."""

    name: str
    probability: Decimal
    filled_quantity: int
    average_price: Decimal | None
    explicit_cost: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ExecutionDistributionError("outcome name is required")
        if (not isinstance(self.probability, Decimal) or not self.probability.is_finite()
                or self.probability < 0 or self.probability > 1):
            raise ExecutionDistributionError("outcome probability must be a Decimal in [0, 1]")
        if type(self.filled_quantity) is not int or self.filled_quantity < 0:
            raise ExecutionDistributionError("filled quantity must be a non-negative integer")
        if (not isinstance(self.explicit_cost, Decimal) or not self.explicit_cost.is_finite()
                or self.explicit_cost < 0):
            raise ExecutionDistributionError("explicit cost must be a finite non-negative Decimal")
        if self.filled_quantity == 0:
            if self.average_price is not None:
                raise ExecutionDistributionError("no-fill outcomes cannot have an execution price")
        elif (not isinstance(self.average_price, Decimal) or not self.average_price.is_finite()
              or self.average_price <= 0):
            raise ExecutionDistributionError("filled outcomes require a finite positive average price")


@dataclass(frozen=True, slots=True)
class ExecutionDistributionSummary:
    requested_quantity: int
    expected_filled_quantity: Decimal
    no_fill_probability: Decimal
    expected_explicit_cost: Decimal
    expected_notional: Decimal
    provenance: ScenarioProvenance
    simulated_outcomes: tuple[ExecutionOutcome, ...]
    brokerage_execution_observed: bool
    evidence_sha256: str


@dataclass(frozen=True, slots=True)
class ExecutionScenarioDistribution:
    """A finite distribution; probabilities must cover all possible outcomes."""

    requested_quantity: int
    outcomes: tuple[ExecutionOutcome, ...]
    provenance: ScenarioProvenance
    source_evidence_sha256: str
    calibration_observation_count: int = 0

    def __post_init__(self) -> None:
        if type(self.requested_quantity) is not int or self.requested_quantity < 1:
            raise ExecutionDistributionError("requested quantity must be a positive integer")
        if not isinstance(self.provenance, ScenarioProvenance):
            raise ExecutionDistributionError("provenance must use the closed ScenarioProvenance enum")
        if not self.outcomes or any(not isinstance(item, ExecutionOutcome) for item in self.outcomes):
            raise ExecutionDistributionError("distribution requires typed execution outcomes")
        names = [item.name for item in self.outcomes]
        if len(set(names)) != len(names):
            raise ExecutionDistributionError("outcome names must be unique")
        if sum((item.probability for item in self.outcomes), Decimal(0)) != Decimal(1):
            raise ExecutionDistributionError("outcome probabilities must sum exactly to one")
        if any(item.filled_quantity > self.requested_quantity for item in self.outcomes):
            raise ExecutionDistributionError("outcome fill cannot exceed the requested quantity")
        if (not isinstance(self.source_evidence_sha256, str) or len(self.source_evidence_sha256) != 64
                or any(char not in "0123456789abcdef" for char in self.source_evidence_sha256)):
            raise ExecutionDistributionError("source evidence must be a lowercase SHA-256")
        if type(self.calibration_observation_count) is not int or self.calibration_observation_count < 0:
            raise ExecutionDistributionError("calibration observation count must be non-negative")
        if self.provenance is ScenarioProvenance.CALIBRATED_PAPER_HISTORY:
            if self.calibration_observation_count < 1:
                raise ExecutionDistributionError("calibrated provenance requires paper observations")
        elif self.calibration_observation_count != 0:
            raise ExecutionDistributionError("calibration count only applies to calibrated paper history")

    def summarize(self) -> ExecutionDistributionSummary:
        expected_filled = sum((row.probability * row.filled_quantity for row in self.outcomes), Decimal(0))
        no_fill = sum((row.probability for row in self.outcomes if row.filled_quantity == 0), Decimal(0))
        expected_cost = sum((row.probability * row.explicit_cost for row in self.outcomes), Decimal(0))
        expected_notional = sum((row.probability * row.filled_quantity * (row.average_price or Decimal(0))
                                 for row in self.outcomes), Decimal(0))
        payload = {
            "requested_quantity": self.requested_quantity,
            "provenance": self.provenance.value,
            "source_evidence_sha256": self.source_evidence_sha256,
            "calibration_observation_count": self.calibration_observation_count,
            "outcomes": [{"name": row.name, "probability": str(row.probability),
                          "filled_quantity": row.filled_quantity,
                          "average_price": str(row.average_price) if row.average_price is not None else None,
                          "explicit_cost": str(row.explicit_cost)} for row in self.outcomes],
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return ExecutionDistributionSummary(
            requested_quantity=self.requested_quantity,
            expected_filled_quantity=expected_filled,
            no_fill_probability=no_fill,
            expected_explicit_cost=expected_cost,
            expected_notional=expected_notional,
            provenance=self.provenance,
            simulated_outcomes=self.outcomes,
            brokerage_execution_observed=False,
            evidence_sha256=digest,
        )
