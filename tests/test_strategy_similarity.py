from financial_brain.research.strategy_similarity import (
    DecisionBehavior,
    SessionReturn,
    SimilarityThresholds,
    StrategySimilarityProfile,
    TradeRecord,
    cluster_similar_strategies,
    compare_profiles,
)
import pytest


def _profile(candidate_id, trial_sha, *, features=("mom_5", "vol_20"), action="BUY",
             trades=True, returns=(0.01, -0.02, 0.015, 0.005), sectors=(("BANKS", 0.7), ("IT", 0.3))):
    decisions = tuple(DecisionBehavior(f"S{i}", "NSE:XYZ", action, 0.5) for i in range(4))
    trade_rows = ((TradeRecord("NSE:XYZ", "S0", "S1", "LONG"),
                   TradeRecord("NSE:XYZ", "S2", "S3", "LONG")) if trades else ())
    pnl = tuple(SessionReturn(f"S{i}", value) for i, value in enumerate(returns))
    return StrategySimilarityProfile(candidate_id, trial_sha, tuple(features), decisions,
                                     trade_rows, tuple(sectors), pnl)


def test_exact_semantic_clones_are_never_counted_as_independent_without_outcome_data():
    left = StrategySimilarityProfile("alpha", "a" * 64, (), (), (), (), ())
    right = StrategySimilarityProfile("renamed", "a" * 64, (), (), (), (), ())

    result = cluster_similar_strategies((right, left))

    assert result.independent_candidate_count == 1
    assert result.clusters[0].members == ("alpha", "renamed")
    assert result.pairs[0].exact_semantic_clone
    assert not result.pairs[0].evidence_complete
    assert result.pairs[0].dependent


def test_candidate_pairs_report_all_five_similarity_dimensions():
    left = _profile("alpha", "a" * 64)
    right = _profile("beta", "b" * 64, returns=(0.011, -0.019, 0.014, 0.004))

    pair = compare_profiles(left, right)

    assert pair.evidence_complete
    assert pair.feature_jaccard == 1.0
    assert pair.behavior_similarity == 1.0
    assert pair.trade_jaccard == 1.0
    assert pair.sector_similarity == 1.0
    assert pair.pnl_similarity is not None and pair.pnl_similarity > 0.8
    assert pair.pnl_correlation is not None and pair.pnl_correlation > 0.99
    assert pair.dependent


def test_missing_dimensions_do_not_imply_independence_or_similarity():
    left = _profile("alpha", "a" * 64, trades=False, returns=())
    right = _profile("beta", "b" * 64, trades=False, returns=())

    pair = compare_profiles(left, right)
    result = cluster_similar_strategies((left, right))

    assert pair.trade_jaccard is None
    assert pair.pnl_similarity is None
    assert not pair.evidence_complete
    assert not pair.dependent
    assert result.independent_candidate_count == 2
    assert result.clusters == ()


def test_complete_linkage_prevents_similarity_chaining_from_merging_distinct_ends():
    a = _profile("A", "a" * 64, features=("x", "y"))
    b = _profile("B", "b" * 64, features=("x", "y", "z"))
    c = _profile("C", "c" * 64, features=("y", "z"))
    thresholds = SimilarityThresholds(features=0.6)

    result = cluster_similar_strategies((c, b, a), thresholds)

    assert result.independent_candidate_count == 2
    assert all(not ("A" in cluster.members and "C" in cluster.members) for cluster in result.clusters)
    assert result == cluster_similar_strategies((a, b, c), thresholds)


def test_pairwise_work_is_bounded_before_building_similarity_matrix():
    profiles = tuple(StrategySimilarityProfile(f"candidate-{i}", f"{i:064x}", (), (), (), (), ())
                     for i in range(513))
    with pytest.raises(ValueError, match="exceeds pairwise clustering bound"):
        cluster_similar_strategies(profiles)
