from __future__ import annotations

import pytest

from financial_brain.learning.fat_tail_risk_sizing import (
    CorrelatedCostScenario,
    FatTailSizingError,
    size_for_correlated_fat_tail_risk,
)


def _scenarios(*, cost_spike=0.001, book_drawdown=0.02):
    rows = []
    for index in range(20):
        crash = index == 0
        rows.append(CorrelatedCostScenario(
            f"scenario-{index:02d}", "a" * 64, "b" * 64,
            (-0.30, -0.30) if crash else (0.01, 0.01),
            (cost_spike, cost_spike) if crash else (0.001, 0.001),
            book_drawdown if crash else 0.0,
        ))
    return tuple(rows)


def test_joint_cvar_sizing_captures_fat_tail_costs_impact_and_correlated_drawdown():
    report = size_for_correlated_fat_tail_risk(
        weights=(0.5, 0.5), scenarios=_scenarios(cost_spike=0.05),
        dataset_sha256="a" * 64, cost_model_sha256="b" * 64,
        risk_budget_fraction=0.15, maximum_size_fraction=0.8,
        impact_coefficient=0.05, tail_probability=0.05, size_step=0.01,
    )
    assert report.selected_size_fraction < report.maximum_size_fraction
    assert report.selected_cvar_loss <= report.risk_budget_fraction
    assert report.scenario_count == 20 and report.asset_count == 2
    assert report.research_only and not report.promotion_authorized


def test_fatter_execution_cost_tail_reduces_or_preserves_feasible_position_size():
    common = dict(weights=(0.5, 0.5), dataset_sha256="a" * 64,
                  cost_model_sha256="b" * 64, risk_budget_fraction=0.15,
                  maximum_size_fraction=0.8, impact_coefficient=0.02,
                  tail_probability=0.05, size_step=0.01)
    low = size_for_correlated_fat_tail_risk(scenarios=_scenarios(cost_spike=0.001), **common)
    high = size_for_correlated_fat_tail_risk(scenarios=_scenarios(cost_spike=0.08), **common)
    assert high.selected_size_fraction <= low.selected_size_fraction


def test_exhausted_existing_book_drawdown_returns_zero_size_and_visible_cvar():
    report = size_for_correlated_fat_tail_risk(weights=(1.0, 0.0),
        scenarios=_scenarios(book_drawdown=0.2), risk_budget_fraction=0.1,
        dataset_sha256="a" * 64, cost_model_sha256="b" * 64, maximum_size_fraction=0.5)
    assert report.selected_size_fraction == 0.0
    assert report.selected_cvar_loss == pytest.approx(0.2)
    assert report.feasible_sizes == ()


def test_mismatched_asset_paths_duplicate_scenarios_and_invalid_bounds_rejected():
    rows = _scenarios()
    bad = (CorrelatedCostScenario("bad", "a" * 64, "b" * 64, (0.1,), (0.1,), 0.0), *rows[1:])
    with pytest.raises(FatTailSizingError, match="same asset vector"):
        size_for_correlated_fat_tail_risk(weights=(1.0, 1.0), scenarios=bad,
            dataset_sha256="a" * 64, cost_model_sha256="b" * 64, risk_budget_fraction=0.1)
    with pytest.raises(FatTailSizingError, match="unique"):
        size_for_correlated_fat_tail_risk(weights=(1.0, 1.0), scenarios=rows[:-1] + (rows[0],),
            dataset_sha256="a" * 64, cost_model_sha256="b" * 64, risk_budget_fraction=0.1)
    with pytest.raises(FatTailSizingError, match="parameters"):
        size_for_correlated_fat_tail_risk(weights=(1.0,), scenarios=rows,
            dataset_sha256="a" * 64, cost_model_sha256="b" * 64, risk_budget_fraction=0.0)


def test_mismatched_dataset_or_cost_model_fails_closed():
    rows = _scenarios()
    with pytest.raises(FatTailSizingError, match="dataset identity"):
        size_for_correlated_fat_tail_risk(weights=(0.5, 0.5), scenarios=rows,
            dataset_sha256="c" * 64, cost_model_sha256="b" * 64, risk_budget_fraction=.1)
    altered = (CorrelatedCostScenario(rows[0].scenario_id, rows[0].dataset_sha256, "c" * 64,
                                     rows[0].asset_returns, rows[0].per_asset_costs,
                                     rows[0].existing_book_drawdown_fraction), *rows[1:])
    with pytest.raises(FatTailSizingError, match="cost-model identity"):
        size_for_correlated_fat_tail_risk(weights=(0.5, 0.5), scenarios=altered,
            dataset_sha256="a" * 64, cost_model_sha256="b" * 64, risk_budget_fraction=.1)
