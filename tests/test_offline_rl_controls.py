
import pytest

from financial_brain.learning.offline_rl_controls import (
    OfflineRLControlError,
    assess_offline_rl_admission,
    build_offline_rl_control_suite,
)


def test_seeded_random_labels_random_policy_and_zero_edge_fixtures_are_reproducible():
    first = build_offline_rl_control_suite(seed=42, observation_count=100)
    again = build_offline_rl_control_suite(seed=42, observation_count=100)
    other = build_offline_rl_control_suite(seed=43, observation_count=100)
    assert first == again
    assert first.suite_sha256 != other.suite_sha256
    assert len(first.random_label_rows) == 100
    assert len(first.random_policy_rows) == 100
    assert sum(first.zero_edge_returns) == pytest.approx(0.0, abs=1e-15)
    assert len({row.row_sha256 for row in first.random_label_rows}) == 100


def test_candidate_must_beat_both_null_controls_and_zero_edge_must_not_create_lift():
    suite = build_offline_rl_control_suite(seed=7)
    good = assess_offline_rl_admission(
        candidate_improvement=0.20, random_label_improvement=0.01,
        random_policy_improvement=0.02, zero_edge_improvement=0.001,
        zero_edge_tolerance=0.005, suite_sha256=suite.suite_sha256,
    )
    assert good.admitted is True
    assert good.reasons == ()
    fabricated = assess_offline_rl_admission(
        candidate_improvement=0.10, random_label_improvement=0.10,
        random_policy_improvement=0.11, zero_edge_improvement=0.02,
        zero_edge_tolerance=0.005, suite_sha256=suite.suite_sha256,
    )
    assert fabricated.admitted is False
    assert fabricated.reasons == (
        "RANDOM_LABEL_CONTROL_MATCHED_OR_BEAT_CANDIDATE",
        "RANDOM_POLICY_CONTROL_MATCHED_OR_BEAT_CANDIDATE",
        "ZERO_EDGE_CONTROL_CREATED_MATERIAL_IMPROVEMENT",
    )


def test_zero_candidate_lift_is_rejected_and_evidence_is_hash_bound():
    suite = build_offline_rl_control_suite(seed=8)
    report = assess_offline_rl_admission(
        candidate_improvement=0.0, random_label_improvement=-0.1,
        random_policy_improvement=-0.1, zero_edge_improvement=0.0,
        zero_edge_tolerance=0.0, suite_sha256=suite.suite_sha256,
    )
    assert report.admitted is False
    assert report.reasons == ("NO_POSITIVE_CANDIDATE_IMPROVEMENT",)
    assert len(report.evidence_sha256) == 64
    with pytest.raises(OfflineRLControlError, match="SHA-256"):
        assess_offline_rl_admission(
            candidate_improvement=0.1, random_label_improvement=0.0,
            random_policy_improvement=0.0, zero_edge_improvement=0.0,
            zero_edge_tolerance=0.0, suite_sha256="bad",
        )


@pytest.mark.parametrize("count", [3, 0, -2])
def test_invalid_fixture_sizes_fail_closed(count):
    with pytest.raises(OfflineRLControlError, match="even integer"):
        build_offline_rl_control_suite(seed=1, observation_count=count)

