from __future__ import annotations

import pytest

from financial_brain.learning.reward_misspecification import (
    RewardMisspecificationError,
    RewardRankingObservation,
    audit_reward_ranking,
)


MODEL = "a" * 64


def rows(*, reverse=False, groups=6):
    result = []
    for index in range(30):
        score = float(index)
        objective = float(29 - index if reverse else index)
        result.append(RewardRankingObservation(
            candidate_id=f"candidate-{index}", holdout_group_id=f"cohort-{index % groups}",
            reward_score=score, economic_objective=objective,
            reward_model_sha256=MODEL, objective_evidence_sha256=f"{index + 1:064x}"))
    return tuple(result)


def test_positive_holdout_ranking_requires_grouped_confidence_bound_and_concordance():
    report = audit_reward_ranking(rows(), objective_name="after_cost_portfolio_alpha", seed=7)
    assert report.observation_count == 30
    assert report.holdout_group_count == 6
    assert report.spearman_rank_correlation == pytest.approx(1.0)
    assert report.spearman_lower_confidence_bound is not None
    assert report.spearman_lower_confidence_bound > 0
    assert report.pairwise_concordance == 1.0
    assert report.promotion_eligible is True


def test_misspecified_reward_ranking_fails_closed_on_holdout():
    report = audit_reward_ranking(rows(reverse=True), objective_name="after_cost_portfolio_alpha")
    assert report.spearman_rank_correlation == pytest.approx(-1.0)
    assert report.promotion_eligible is False
    assert report.reason == "REWARD_RANKING_NOT_SUPPORTED_ON_HOLDOUT"


def test_audit_abstains_on_insufficient_holdout_groups_and_rejects_training_rows():
    small = audit_reward_ranking(rows(groups=2), objective_name="net_alpha",
                                 minimum_holdout_groups=3)
    assert small.promotion_eligible is False
    assert small.reason == "INSUFFICIENT_HOLDOUT_GROUPS"
    with pytest.raises(RewardMisspecificationError, match="HOLDOUT rows only"):
        RewardRankingObservation("candidate", "session", 1, 1, MODEL, "b" * 64,
                                 partition="TRAIN")


def test_one_frozen_model_and_unique_candidate_per_comparison_are_required():
    data = list(rows())
    data[-1] = RewardRankingObservation(
        candidate_id=data[-1].candidate_id, holdout_group_id=data[-1].holdout_group_id,
        reward_score=data[-1].reward_score, economic_objective=data[-1].economic_objective,
        reward_model_sha256="b" * 64, objective_evidence_sha256=data[-1].objective_evidence_sha256)
    with pytest.raises(RewardMisspecificationError, match="one frozen reward model"):
        audit_reward_ranking(data, objective_name="net_alpha")


def test_bootstrap_report_is_deterministic_for_frozen_seed():
    first = audit_reward_ranking(rows(), objective_name="net_alpha", seed=11)
    second = audit_reward_ranking(rows(), objective_name="net_alpha", seed=11)
    assert first.report_sha256 == second.report_sha256
