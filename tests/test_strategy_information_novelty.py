from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from financial_brain.research.strategy_source_families import StrategySourceFamily
from financial_brain.research.strategy_information_novelty import (
    FeatureInformationLineage, FoldPrediction, InformationNoveltyError,
    MarginalInformationStatus, NoveltyKind, classify_feature_novelty,
    evaluate_marginal_information,
)


SOURCE = "a" * 64
TRANSFORM = "b" * 64
OUTCOME = "c" * 64
INCUMBENT_MODEL = "d" * 64
CANDIDATE_MODEL = "e" * 64
PROTOCOL = "f" * 64


def _lineage(source: str = SOURCE, transform: str = TRANSFORM) -> FeatureInformationLineage:
    return FeatureInformationLineage("new_feature", StrategySourceFamily.MOMENTUM, source, transform)


def _predictions(*, candidate_value: float, count: int = 60) -> tuple[FoldPrediction, ...]:
    rows = []
    origin = datetime(2025, 1, 1, tzinfo=UTC)
    fold_size = max(1, count // 3)
    for index in range(count):
        decision = origin + timedelta(days=index)
        fold = f"fold-{index // fold_size}"
        rows.append(FoldPrediction(fold, decision - timedelta(days=1), decision,
            decision - timedelta(minutes=1), decision + timedelta(days=1), 1.0, 0.0, candidate_value))
    return tuple(rows)


def _evaluate(candidate_value: float, count: int = 60):
    return evaluate_marginal_information(
        candidate=_lineage(transform="9" * 64),
        incumbent_features=(_lineage(),),
        predictions=_predictions(candidate_value=candidate_value, count=count),
        outcome_manifest_sha256=OUTCOME,
        incumbent_model_sha256=INCUMBENT_MODEL,
        candidate_model_sha256=CANDIDATE_MODEL,
        evaluation_protocol_sha256=PROTOCOL,
        minimum_observations=30,
        minimum_material_gain=0.1,
    )


def test_lineage_separates_new_source_from_same_candle_new_transform():
    incumbent = (_lineage(),)
    assert classify_feature_novelty(_lineage(transform="9" * 64), incumbent) is \
        NoveltyKind.NEW_TRANSFORM_SAME_SOURCE
    assert classify_feature_novelty(_lineage(source="9" * 64), incumbent) is \
        NoveltyKind.NEW_INFORMATION_SOURCE
    assert classify_feature_novelty(_lineage(), incumbent) is NoveltyKind.DUPLICATE_FEATURE


def test_incremental_information_requires_frozen_oos_improvement_and_is_hash_bound():
    report = _evaluate(0.5)
    assert report.novelty_kind is NoveltyKind.NEW_TRANSFORM_SAME_SOURCE
    assert report.status is MarginalInformationStatus.EXISTS
    assert report.mean_squared_error_gain == pytest.approx(0.75)
    assert report.confidence_interval_95[0] > 0.1
    assert report.verify_hash()


def test_marginal_information_is_not_detected_or_inconclusive_when_unsupported():
    assert _evaluate(-1.0).status is MarginalInformationStatus.NOT_DETECTED
    assert _evaluate(0.5, count=12).status is MarginalInformationStatus.INCONCLUSIVE


def test_evaluation_rejects_future_feature_availability_and_discontiguous_folds():
    rows = list(_predictions(candidate_value=0.5))
    with pytest.raises(InformationNoveltyError, match="unavailable"):
        rows[0] = replace(rows[0], feature_available_at=rows[0].decision_at + timedelta(seconds=1))
    rows = list(_predictions(candidate_value=0.5))
    rows[40] = replace(rows[40], fold_id="fold-0")
    with pytest.raises(InformationNoveltyError, match="contiguous"):
        _evaluate_with(tuple(rows))


def _evaluate_with(rows: tuple[FoldPrediction, ...]):
    return evaluate_marginal_information(
        candidate=_lineage(transform="9" * 64), incumbent_features=(_lineage(),), predictions=rows,
        outcome_manifest_sha256=OUTCOME, incumbent_model_sha256=INCUMBENT_MODEL,
        candidate_model_sha256=CANDIDATE_MODEL, evaluation_protocol_sha256=PROTOCOL,
    )
