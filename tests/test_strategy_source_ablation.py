from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from financial_brain.research.strategy_source_families import StrategySourceFamily
from financial_brain.research.strategy_source_ablation import (
    ConditionalPermutationRow, SourceAblationError, SourceAttributionStatus,
    conditional_permutation_sources, evaluate_source_attribution,
)


SEED = 27


def _rows(*, full: float = 0.5, ablated: float = 0.0, permuted: float = 0.0,
          count: int = 40):
    groups = tuple((f"fold-{i // 20}", "sector-1", f"obs-{i}") for i in range(count))
    donors = conditional_permutation_sources(groups, seed=SEED)
    by_id = {observation_id: float(i) for i, (_, _, observation_id) in enumerate(groups)}
    start = datetime(2025, 1, 1, tzinfo=UTC)
    rows = []
    for index, (fold, stratum, observation_id) in enumerate(groups):
        decision = start + timedelta(days=index)
        donor = donors[observation_id]
        rows.append(ConditionalPermutationRow(
            fold, observation_id, stratum, observation_id, donor,
            decision - timedelta(days=1), by_id[observation_id], by_id[donor],
            decision, decision - timedelta(minutes=1), decision - timedelta(minutes=1),
            decision + timedelta(days=1), 1.0, full, ablated, permuted,
        ))
    return tuple(rows)


def _evaluate(rows):
    return evaluate_source_attribution(
        source_family=StrategySourceFamily.PRICE_VOLUME, rows=rows,
        permutation_seed=SEED, source_manifest_sha256="a" * 64,
        model_sha256="b" * 64, outcome_manifest_sha256="c" * 64,
        evaluation_protocol_sha256="d" * 64, minimum_observations=30,
        minimum_material_gain=0.1,
    )


def test_conditional_permutation_and_targeted_ablation_identify_material_source():
    report = _evaluate(_rows())
    assert report.status is SourceAttributionStatus.SOURCE_DRIVES_GAIN
    assert report.ablation_gain == pytest.approx(0.75)
    assert report.conditional_permutation_gain == pytest.approx(0.75)
    assert report.ablation_gain_ci95[0] > 0.1
    assert report.verify_hash()


def test_no_marginal_source_gain_and_small_sample_are_not_promoted():
    assert _evaluate(_rows(full=0.0, ablated=0.0, permuted=0.0)).status is \
        SourceAttributionStatus.NO_MATERIAL_GAIN
    report = evaluate_source_attribution(
        source_family=StrategySourceFamily.PRICE_VOLUME, rows=_rows(count=24),
        permutation_seed=SEED, source_manifest_sha256="a" * 64,
        model_sha256="b" * 64, outcome_manifest_sha256="c" * 64,
        evaluation_protocol_sha256="d" * 64, minimum_observations=30,
    )
    assert report.status is SourceAttributionStatus.INCONCLUSIVE


def test_wrong_seed_donor_future_condition_and_missing_strata_fail_closed():
    rows = list(_rows())
    rows[0] = replace(rows[0], permuted_from_observation_id="obs-0")
    with pytest.raises(SourceAblationError, match="frozen seed"):
        _evaluate(tuple(rows))
    rows = list(_rows())
    with pytest.raises(SourceAblationError, match="available at decision"):
        rows[0] = replace(rows[0], stratum_available_at=rows[0].decision_at + timedelta(seconds=1))
    with pytest.raises(SourceAblationError, match="at least two"):
        conditional_permutation_sources((("f", "singleton", "only"),), seed=SEED)
