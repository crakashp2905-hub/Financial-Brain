from __future__ import annotations

import pytest

from financial_brain.learning.offline_rl_sensitivity import (
    OfflineRLSensitivityError,
    OfflineRLSensitivityPlan,
    SensitivityObservation,
    analyze_offline_rl_sensitivity,
)


def _plan(**overrides):
    levels = {
        "support_penalty": (0.0, 1.0),
        "expectile": (0.5, 0.8),
        "discount_factor": (0.9, 0.99),
        "reward_scale": (1.0,),
        "action_discretization": (2,),
        "transaction_cost_multiplier": (1.0, 2.0),
    }
    levels.update(overrides.pop("levels", {}))
    return OfflineRLSensitivityPlan.create(
        levels=levels, dataset_sha256="a" * 64, evaluator_sha256="b" * 64,
        frozen_at_utc="2026-11-30T12:00:00Z", seed=42, **overrides,
    )


def test_full_factorial_grid_and_report_are_frozen_and_complete():
    plan = _plan()
    assert len(plan.variants) == 16
    observations = tuple(
        SensitivityObservation(variant, float(sum(float(v) for _, v in variant)))
        for variant in plan.variants
    )
    report = analyze_offline_rl_sensitivity(plan, observations)
    assert report.completed_count == 16
    assert report.failed_count == 0
    assert report.axis_ranges["support_penalty"]["range"] == pytest.approx(1.0)
    assert report.research_only and not report.promotion_authorized


def test_every_variant_including_failures_must_be_reported():
    plan = _plan()
    results = tuple(SensitivityObservation(v, None, "diverged") for v in plan.variants[:-1])
    with pytest.raises(OfflineRLSensitivityError, match="one result"):
        analyze_offline_rl_sensitivity(plan, results)


def test_failed_variant_is_preserved_in_full_grid_denominator():
    plan = _plan()
    observations = tuple(
        SensitivityObservation(v, None, "convergence failure") if i == 0
        else SensitivityObservation(v, 0.01)
        for i, v in enumerate(plan.variants)
    )
    report = analyze_offline_rl_sensitivity(plan, observations)
    assert (report.completed_count, report.failed_count) == (15, 1)


def test_duplicate_and_unregistered_variants_are_rejected():
    plan = _plan()
    one = SensitivityObservation(plan.variants[0], 0.0)
    with pytest.raises(OfflineRLSensitivityError, match="duplicate"):
        analyze_offline_rl_sensitivity(plan, (one, one))
    unregistered = ((), 0.0)
    with pytest.raises(OfflineRLSensitivityError, match="outside"):
        analyze_offline_rl_sensitivity(plan, (SensitivityObservation(unregistered, 0.0),))


@pytest.mark.parametrize("name,value", [
    ("expectile", (1.0,)), ("discount_factor", (1.1,)),
    ("reward_scale", (0.0,)), ("support_penalty", (-0.1,)),
    ("action_discretization", (0,)), ("transaction_cost_multiplier", (-1.0,)),
])
def test_invalid_sensitivity_values_fail_closed(name, value):
    with pytest.raises(OfflineRLSensitivityError):
        _plan(levels={name: value})


def test_all_six_dimensions_and_verified_provenance_are_required():
    levels = {"expectile": (0.7,)}
    with pytest.raises(OfflineRLSensitivityError, match="all six"):
        OfflineRLSensitivityPlan.create(levels=levels, dataset_sha256="a" * 64,
            evaluator_sha256="b" * 64, frozen_at_utc="2026-11-30T12:00:00Z", seed=1)
    with pytest.raises(OfflineRLSensitivityError, match="hashes"):
        OfflineRLSensitivityPlan.create(levels={k: (1,) for k in (
            "support_penalty", "expectile", "discount_factor", "reward_scale",
            "action_discretization", "transaction_cost_multiplier")},
            dataset_sha256="bad", evaluator_sha256="b" * 64,
            frozen_at_utc="2026-11-30T12:00:00Z", seed=1)

