from decimal import Decimal

import pytest

from financial_brain.forward_edge.execution_distribution import (
    ExecutionDistributionError,
    ExecutionOutcome,
    ExecutionScenarioDistribution,
    ScenarioProvenance,
)


SHA = "a" * 64


def test_distribution_preserves_no_fill_partial_fill_and_explicit_cost_expectations():
    distribution = ExecutionScenarioDistribution(
        requested_quantity=10,
        outcomes=(
            ExecutionOutcome("no-fill", Decimal("0.2"), 0, None),
            ExecutionOutcome("partial", Decimal("0.5"), 4, Decimal("100"), Decimal("1.20")),
            ExecutionOutcome("full", Decimal("0.3"), 10, Decimal("100.1"), Decimal("3")),
        ),
        provenance=ScenarioProvenance.SYNTHETIC_STRESS,
        source_evidence_sha256=SHA,
    )

    result = distribution.summarize()

    assert result.expected_filled_quantity == Decimal("5.0")
    assert result.no_fill_probability == Decimal("0.2")
    assert result.expected_explicit_cost == Decimal("1.5")
    assert result.expected_notional == Decimal("500.30")
    assert result.brokerage_execution_observed is False
    assert result.provenance is ScenarioProvenance.SYNTHETIC_STRESS
    assert len(result.evidence_sha256) == 64


def test_probability_mass_must_cover_all_scenarios():
    with pytest.raises(ExecutionDistributionError, match="sum exactly to one"):
        ExecutionScenarioDistribution(
            2, (ExecutionOutcome("miss", Decimal("0.9"), 0, None),),
            ScenarioProvenance.OBSERVED_MARKET_INPUTS, SHA,
        )


def test_simulated_fill_cannot_exceed_order_or_exist_without_price():
    with pytest.raises(ExecutionDistributionError, match="positive average price"):
        ExecutionOutcome("fill", Decimal(1), 1, None)
    with pytest.raises(ExecutionDistributionError, match="exceed the requested"):
        ExecutionScenarioDistribution(
            1, (ExecutionOutcome("oversized", Decimal(1), 2, Decimal("10")),),
            ScenarioProvenance.OBSERVED_MARKET_INPUTS, SHA,
        )


def test_calibrated_label_requires_explicit_paper_history_support():
    row = ExecutionOutcome("fill", Decimal(1), 1, Decimal("10"))
    with pytest.raises(ExecutionDistributionError, match="requires paper observations"):
        ExecutionScenarioDistribution(1, (row,), ScenarioProvenance.CALIBRATED_PAPER_HISTORY, SHA)
    calibrated = ExecutionScenarioDistribution(
        1, (row,), ScenarioProvenance.CALIBRATED_PAPER_HISTORY, SHA, calibration_observation_count=25
    )
    assert calibrated.summarize().brokerage_execution_observed is False


def test_distribution_rejects_duplicate_scenario_names_and_bad_evidence_digest():
    rows = (ExecutionOutcome("x", Decimal("0.5"), 0, None),
            ExecutionOutcome("x", Decimal("0.5"), 0, None))
    with pytest.raises(ExecutionDistributionError, match="unique"):
        ExecutionScenarioDistribution(1, rows, ScenarioProvenance.SYNTHETIC_STRESS, SHA)
    with pytest.raises(ExecutionDistributionError, match="lowercase SHA-256"):
        ExecutionScenarioDistribution(
            1, (ExecutionOutcome("miss", Decimal(1), 0, None),),
            ScenarioProvenance.SYNTHETIC_STRESS, "bad",
        )
