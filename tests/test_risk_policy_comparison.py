from __future__ import annotations

import pytest
from dataclasses import replace

from financial_brain.learning.risk_policy_comparison import (
    REQUIRED_RISK_POLICIES,
    MatchedRiskEpisode,
    RiskPolicyComparisonError,
    compare_matched_risk_policies,
    verify_matched_risk_policy_report,
)


def _cohort():
    rows = []
    for index in range(40):
        mean = 0.01 if index % 2 else -0.005
        gross = {
            "MEAN_RETURN": mean,
            "MEAN_VARIANCE": mean - (0.02 if index == 0 else 0.0),
            "CVAR": 0.007 if index % 4 else -0.003,
            "DOWNSIDE_UTILITY": mean,
        }
        costs = {policy: (0.001 + (index % 3) * 0.0001) for policy in REQUIRED_RISK_POLICIES}
        rows.append(MatchedRiskEpisode(f"episode-{index:03d}", "a" * 64, "b" * 64, gross, costs))
    return tuple(rows)


def test_all_risk_policies_use_identical_episodes_and_after_cost_returns():
    report = compare_matched_risk_policies(episodes=_cohort(), dataset_sha256="a" * 64,
                                           cost_model_sha256="b" * 64)
    assert report.episode_count == 40
    assert tuple(metric.policy for metric in report.metrics) == REQUIRED_RISK_POLICIES
    mean = report.metrics[0]
    assert mean.mean_net_return == pytest.approx(0.0014025)
    assert mean.cvar_lower_tail_return < mean.mean_net_return
    assert report.research_only and not report.promotion_authorized
    assert len(report.scored_returns_sha256) == len(report.scored_costs_sha256) == 64
    assert verify_matched_risk_policy_report(report)


def test_policy_costs_change_net_metrics_and_cost_model_identity_is_frozen():
    rows = list(_cohort())
    first = compare_matched_risk_policies(episodes=tuple(rows), dataset_sha256="a" * 64,
                                          cost_model_sha256="b" * 64)
    rows = [MatchedRiskEpisode(row.episode_id, row.data_sha256, row.cost_model_sha256, row.gross_returns,
                               {**row.cost_fractions, "CVAR": row.cost_fractions["CVAR"] + 0.01})
            for row in rows]
    second = compare_matched_risk_policies(episodes=tuple(rows), dataset_sha256="a" * 64,
                                           cost_model_sha256="b" * 64)
    assert second.metrics[2].mean_net_return < first.metrics[2].mean_net_return
    assert first.cost_model_sha256 == second.cost_model_sha256
    assert first.scored_costs_sha256 != second.scored_costs_sha256


def test_unmatched_missing_duplicate_and_invalid_episodes_are_rejected():
    rows = _cohort()
    with pytest.raises(RiskPolicyComparisonError, match="identical episode"):
        compare_matched_risk_policies(episodes=(MatchedRiskEpisode(
            "missing", "a" * 64, "b" * 64, {"MEAN_RETURN": 0.0}, {"MEAN_RETURN": 0.0}), *rows[1:]),
            dataset_sha256="a" * 64, cost_model_sha256="b" * 64)
    with pytest.raises(RiskPolicyComparisonError, match="unique"):
        compare_matched_risk_policies(episodes=rows[:-1] + (rows[0],), dataset_sha256="a" * 64,
                                      cost_model_sha256="b" * 64)
    altered = (MatchedRiskEpisode(rows[0].episode_id, "c" * 64, rows[0].cost_model_sha256, rows[0].gross_returns,
                                  rows[0].cost_fractions), *rows[1:])
    with pytest.raises(RiskPolicyComparisonError, match="identity"):
        compare_matched_risk_policies(episodes=altered, dataset_sha256="a" * 64,
                                      cost_model_sha256="b" * 64)


def test_each_episode_must_attest_the_same_cost_model_and_scored_costs_are_hashed():
    rows = list(_cohort())
    bad = rows[0]
    rows[0] = MatchedRiskEpisode(bad.episode_id, bad.data_sha256, "c" * 64,
                                 bad.gross_returns, bad.cost_fractions)
    with pytest.raises(RiskPolicyComparisonError, match="cost-model identity"):
        compare_matched_risk_policies(episodes=tuple(rows), dataset_sha256="a" * 64,
                                      cost_model_sha256="b" * 64)
    report = compare_matched_risk_policies(episodes=_cohort(), dataset_sha256="a" * 64,
                                           cost_model_sha256="b" * 64)
    assert len(report.scored_costs_sha256) == 64


def test_minimum_matched_sample_and_hashes_are_required():
    with pytest.raises(RiskPolicyComparisonError, match="20"):
        compare_matched_risk_policies(episodes=_cohort()[:19], dataset_sha256="a" * 64,
                                      cost_model_sha256="b" * 64)
    with pytest.raises(RiskPolicyComparisonError, match="SHA-256"):
        compare_matched_risk_policies(episodes=_cohort(), dataset_sha256="bad",
                                      cost_model_sha256="b" * 64)


def test_episode_policy_outcomes_are_snapshotted_and_immutable():
    returns = {policy: 0.01 for policy in REQUIRED_RISK_POLICIES}
    costs = {policy: 0.001 for policy in REQUIRED_RISK_POLICIES}
    row = MatchedRiskEpisode("episode", "a" * 64, "b" * 64, returns, costs)
    returns["MEAN_RETURN"] = 100.0
    costs["MEAN_RETURN"] = 0.0
    assert row.gross_returns["MEAN_RETURN"] == pytest.approx(0.01)
    assert row.cost_fractions["MEAN_RETURN"] == pytest.approx(0.001)
    with pytest.raises(TypeError):
        row.gross_returns["MEAN_RETURN"] = 100.0


def test_report_verifier_rejects_tampered_metrics_parameters_and_provenance():
    report = compare_matched_risk_policies(episodes=_cohort(), dataset_sha256="a" * 64,
                                           cost_model_sha256="b" * 64)
    changed_metric = replace(report.metrics[0], mean_net_return=999.0)
    assert not verify_matched_risk_policy_report(replace(
        report, metrics=(changed_metric, *report.metrics[1:]),
    ))
    assert not verify_matched_risk_policy_report(replace(report, tail_probability=.1))
    assert not verify_matched_risk_policy_report(replace(report, scored_costs_sha256="c" * 64))
    assert not verify_matched_risk_policy_report(replace(report, promotion_authorized=True))
