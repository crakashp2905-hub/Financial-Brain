from __future__ import annotations

import pytest

from financial_brain.learning.stress_scenarios import (
    SCENARIO_KINDS,
    HistoricalStressBlock,
    StressScenarioError,
    build_stress_scenario_family,
)


def _block(block_id="nse-block-001"):
    return HistoricalStressBlock(block_id, "a" * 64,
        (0.01, -0.02, 0.03, -0.04), (0.10, 0.12, 0.11, 0.20), reversal_start=2)


def test_versioned_family_contains_historical_and_all_transparent_perturbations():
    family = build_stress_scenario_family(blocks=(_block(),), version="2.1.0",
        crash_shock=0.15, volatility_multiplier=2.5, margin_multiplier=3.0)
    assert family.version == "2.1.0"
    assert {scenario.kind for scenario in family.scenarios} == set(SCENARIO_KINDS)
    by_kind = {scenario.kind: scenario for scenario in family.scenarios}
    assert by_kind["HISTORICAL"].returns == _block().returns
    assert by_kind["CRASH"].returns[2] == pytest.approx(-0.12)
    assert by_kind["REVERSAL"].returns[2:] == pytest.approx((-0.03, 0.04))
    assert by_kind["VOLATILITY_EXPANSION"].returns[1] == pytest.approx(-0.05)
    assert by_kind["MARGIN_SPIKE"].margin_fractions[3] == pytest.approx(0.60)
    assert family.research_only and not family.promotion_authorized


def test_scenario_generation_is_deterministic_and_source_block_hash_bound():
    first = build_stress_scenario_family(blocks=(_block(),))
    second = build_stress_scenario_family(blocks=(_block(),))
    assert first == second
    assert all(item.source_sha256 == "a" * 64 for item in first.scenarios)
    assert all(len(item.block_sha256) == len(item.scenario_sha256) == 64 for item in first.scenarios)


def test_invalid_provenance_alignment_values_and_duplicate_blocks_are_rejected():
    with pytest.raises(StressScenarioError, match="source"):
        build_stress_scenario_family(blocks=(HistoricalStressBlock("bad", "bad", (0.1,), (0.1,), 0),))
    with pytest.raises(StressScenarioError, match="aligned"):
        build_stress_scenario_family(blocks=(HistoricalStressBlock("bad", "a" * 64,
            (0.1, 0.2), (0.1,), 0),))
    with pytest.raises(StressScenarioError, match="unique"):
        build_stress_scenario_family(blocks=(_block(), _block()))
    with pytest.raises(StressScenarioError, match="finite"):
        build_stress_scenario_family(blocks=(HistoricalStressBlock("bad", "a" * 64,
            (float("nan"),), (0.1,), 0),))


def test_invalid_perturbation_parameters_fail_closed():
    with pytest.raises(StressScenarioError, match="multipliers"):
        build_stress_scenario_family(blocks=(_block(),), volatility_multiplier=1.0)
    with pytest.raises(StressScenarioError, match="shock"):
        build_stress_scenario_family(blocks=(_block(),), crash_shock=0)
