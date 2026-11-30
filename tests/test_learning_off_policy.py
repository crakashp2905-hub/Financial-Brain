import pytest
from hypothesis import given, settings, strategies as st
from datetime import datetime, timezone

from financial_brain.learning.behavior_logging import (
    BehaviorPolicyLoggingReceipt, probability_distribution_sha256,
)
from financial_brain.learning.off_policy import (
    LoggedBanditDecision,
    OffPolicyError,
    evaluate_logged_policy,
)


def _balanced_logs() -> tuple[LoggedBanditDecision, ...]:
    rows = []
    for i in range(500):
        for action, reward in (("A", 1.0 if i < 250 else 0.6), ("B", 0.2)):
            decision_id = f"{action.lower()}-{i}"
            behavior = {"A": 0.5, "B": 0.5}
            receipt = BehaviorPolicyLoggingReceipt(
                decision_id, "fixture-behavior", "v1", datetime(2026, 1, 1, tzinfo=timezone.utc),
                datetime(2026, 1, 1, tzinfo=timezone.utc), probability_distribution_sha256(behavior),
                f"{i + (0 if action == 'A' else 500):064x}",
            )
            target = {"A": 1.0, "B": 0.0}
            values = {"A": 0.8, "B": 0.2}
            rows.append(LoggedBanditDecision(decision_id, action, reward, target, behavior, values, receipt))
    return tuple(rows)


def test_supported_estimators_match_exact_synthetic_target_value() -> None:
    result = evaluate_logged_policy(_balanced_logs(), variant_id="synthetic-unclipped-v1")
    assert result["status"] == "OPE_ESTIMATE"
    estimates = result["estimates"]
    assert estimates["direct_method"] == pytest.approx(0.8)
    assert estimates["ips"] == pytest.approx(0.8)
    assert estimates["self_normalized_ips"] == pytest.approx(0.8)
    assert estimates["doubly_robust"] == pytest.approx(0.8)
    assert result["effective_sample_size"] == pytest.approx(500)


def test_clipping_is_an_explicit_variant_and_reports_sensitivity_inputs() -> None:
    result = evaluate_logged_policy(
        _balanced_logs(), variant_id="synthetic-clip-1-v1", max_importance_weight=1.0,
    )
    assert result["variant_id"] == "synthetic-clip-1-v1"
    assert result["clipped_weight_count"] == 500
    assert result["max_raw_importance_weight"] == pytest.approx(2.0)
    assert result["max_used_importance_weight"] == pytest.approx(1.0)
    assert result["estimates"]["ips"] == pytest.approx(0.4)
    assert result["estimates"]["self_normalized_ips"] == pytest.approx(0.8)


def test_missing_propensity_and_unsupported_action_return_no_valid_ope() -> None:
    missing = LoggedBanditDecision("missing", "A", 1.0, {"A": 1.0}, None)
    result = evaluate_logged_policy((missing,), variant_id="missing-propensity-v1")
    assert result["status"] == "NO_VALID_OPE"
    assert result["reason"] == "BEHAVIOR_PROPENSITY_MISSING"

    no_receipt = LoggedBanditDecision("no-receipt", "A", 1.0, {"A": 1.0}, {"A": 1.0})
    result = evaluate_logged_policy((no_receipt,), variant_id="no-propensity-receipt-v1")
    assert result["status"] == "NO_VALID_OPE"
    assert result["reason"] == "BEHAVIOR_PROPENSITY_RECEIPT_MISSING"

    behavior = {"A": 1.0, "B": 0.0}
    receipt = BehaviorPolicyLoggingReceipt(
        "unsupported", "fixture-behavior", "v1", datetime(2026, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 1, 1, tzinfo=timezone.utc), probability_distribution_sha256(behavior), "a" * 64,
    )
    unsupported = LoggedBanditDecision(
        "unsupported", "A", 1.0, {"A": 0.5, "B": 0.5}, behavior,
        behavior_logging_receipt=receipt,
    )
    result = evaluate_logged_policy((unsupported,), variant_id="unsupported-action-v1")
    assert result["status"] == "NO_VALID_OPE"
    assert result["reason"] == "TARGET_ACTION_OUTSIDE_BEHAVIOR_SUPPORT"
    assert result["estimates"] == {}


def test_low_effective_sample_size_refuses_estimates() -> None:
    result = evaluate_logged_policy(
        _balanced_logs(), variant_id="synthetic-ess-v1", minimum_effective_sample_size=501,
    )
    assert result["status"] == "NO_VALID_OPE"
    assert result["reason"] == "INSUFFICIENT_WEIGHTED_SUPPORT"
    assert result["estimates"] == {}


def test_doubly_robust_is_not_reported_without_action_value_model_inputs() -> None:
    behavior = {"CASH": 1.0}
    rows = tuple(LoggedBanditDecision(
        f"single-{index}", "CASH", 0.0, behavior, behavior,
        behavior_logging_receipt=BehaviorPolicyLoggingReceipt(
            f"single-{index}", "fixture-behavior", "v1", datetime(2026, 1, 1, tzinfo=timezone.utc),
            datetime(2026, 1, 1, tzinfo=timezone.utc), probability_distribution_sha256(behavior),
            f"{index + 1:064x}",
        ),
    ) for index in range(30))
    result = evaluate_logged_policy(rows, variant_id="no-direct-model-v1")
    assert result["status"] == "OPE_ESTIMATE"
    assert result["estimates"]["ips"] == 0.0
    assert result["estimates"]["doubly_robust"] is None
    assert result["effective_sample_size"] == 30


def test_invalid_probabilities_and_duplicate_ids_are_rejected() -> None:
    with pytest.raises(OffPolicyError, match="sum to one"):
        LoggedBanditDecision("bad", "A", 0.0, {"A": 0.7, "B": 0.2}, {"A": 0.5, "B": 0.5})
    row = LoggedBanditDecision("same", "A", 0.0, {"A": 1.0}, {"A": 1.0})
    with pytest.raises(OffPolicyError, match="unique"):
        evaluate_logged_policy((row, row), variant_id="duplicate-v1")


@given(target_a_percent=st.integers(min_value=1, max_value=99))
@settings(max_examples=50, derandomize=True)
def test_property_any_positive_target_mass_without_behavior_support_blocks_ope(
    target_a_percent: int,
) -> None:
    target_a = target_a_percent / 100.0
    row = LoggedBanditDecision(
        "generated-support-case", "B", 1.0,
        {"A": target_a, "B": 1.0 - target_a},
        {"A": 0.0, "B": 1.0},
        behavior_logging_receipt=BehaviorPolicyLoggingReceipt(
            "generated-support-case", "fixture-behavior", "v1",
            datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 1, 1, tzinfo=timezone.utc),
            probability_distribution_sha256({"A": 0.0, "B": 1.0}), "f" * 64,
        ),
    )
    report = evaluate_logged_policy(
        (row,), variant_id="property-unsupported-v1", minimum_effective_sample_size=1,
    )
    assert report["status"] == "NO_VALID_OPE"
    assert report["reason"] == "TARGET_ACTION_OUTSIDE_BEHAVIOR_SUPPORT"
    assert report["estimates"] == {}


def test_distribution_edit_after_receipt_fails_closed() -> None:
    behavior = {"A": 0.5, "B": 0.5}
    receipt = BehaviorPolicyLoggingReceipt(
        "bound", "fixture-behavior", "v1", datetime(2026, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 1, 1, tzinfo=timezone.utc), probability_distribution_sha256(behavior), "c" * 64,
    )
    changed = LoggedBanditDecision("bound", "A", 1.0, {"A": 1.0, "B": 0.0},
                                  {"A": 0.9, "B": 0.1}, behavior_logging_receipt=receipt)
    report = evaluate_logged_policy((changed,), variant_id="tampered-propensity-v1")
    assert report["status"] == "NO_VALID_OPE"
    assert report["reason"] == "BEHAVIOR_PROPENSITY_RECEIPT_MISMATCH"
