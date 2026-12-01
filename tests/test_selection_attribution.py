from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.learning.selection_attribution import (
    SelectionAttributionConfig,
    SelectionAttributionError,
    SelectionAttributionSession,
    attribute_selection_uplift,
)
from financial_brain.learning.trajectory import TransitionEvidence


START = datetime(2026, 1, 1, tzinfo=timezone.utc)
FROZEN = START - timedelta(days=2)


def config(**changes):
    values = {
        "trial_id": "selector-timing-vs-exposure-v1", "preregistration_sha256": "d" * 64,
        "predeclared_at": START - timedelta(days=3), "policy_frozen_at": FROZEN,
        "trial_number": 1, "trial_budget": 5, "block_length_sessions": 4,
        "bootstrap_replicates": 500, "minimum_sessions": 12, "seed": "frozen-test",
    }
    values.update(changes)
    return SelectionAttributionConfig(**values)


def sessions(count=24, *, selector_alpha=2.0, selector_beta=1.5,
             selector_cost=7.0, market=4.0, factor=8.0):
    rows = []
    for index in range(count):
        decided = START + timedelta(days=index)
        rows.append(SelectionAttributionSession(
            ordinal=index + 1, session_id=f"nse-{index + 1}", decided_at=decided,
            matured_at=decided + timedelta(hours=6),
            selector_alpha_bps=selector_alpha, selector_market_beta=1.0,
            selector_factor_beta=selector_beta, selector_cost_bps=selector_cost,
            control_alpha_bps=0.0, control_market_beta=1.0,
            control_factor_beta=1.0, control_cost_bps=5.0,
            market_return_bps=market, factor_return_bps=factor,
            source_event_sha256=f"{index + 1:064x}",
            selector_decision_sha256=f"{index + 100:064x}",
            control_decision_sha256=f"{index + 1000:064x}",
            evidence=TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
            quote_backed=True,
        ))
    return tuple(rows)


def report(rows=None, cfg=None):
    return attribute_selection_uplift(
        rows or sessions(), selector_policy_sha256="a" * 64,
        control_policy_sha256="b" * 64, factor_manifest_sha256="c" * 64,
        cost_schedule_sha256="e" * 64, config=cfg or config(),
    )


def test_matched_bridge_separates_selection_exposure_and_cost_and_reconciles():
    result = report()
    assert result.component_mean_bps["selection_timing_bps"] == pytest.approx(2.0)
    assert result.component_mean_bps["factor_exposure_bps"] == pytest.approx(4.0)
    assert result.component_mean_bps["cost_difference_bps"] == pytest.approx(-2.0)
    assert result.observed_mean_uplift_bps == pytest.approx(4.0)
    assert result.reconstructed_mean_uplift_bps == pytest.approx(result.observed_mean_uplift_bps)
    assert result.mean_bridge_residual_bps == pytest.approx(0.0)
    assert result.promotion_authorized is False
    assert report().report_sha256 == result.report_sha256


def test_selection_timing_can_be_negative_even_when_total_uplift_is_positive():
    result = report(sessions(selector_alpha=-1, selector_beta=3, selector_cost=4))
    assert result.component_mean_bps["selection_timing_bps"] == pytest.approx(-1)
    assert result.component_mean_bps["factor_exposure_bps"] == pytest.approx(16)
    assert result.observed_mean_uplift_bps == pytest.approx(16)


def test_factor_manifest_receipt_and_source_evidence_are_mandatory():
    with pytest.raises(SelectionAttributionError, match="lowercase SHA"):
        attribute_selection_uplift(
            sessions(), selector_policy_sha256="a" * 64, control_policy_sha256="b" * 64,
            factor_manifest_sha256="not-a-hash", cost_schedule_sha256="e" * 64, config=config(),
        )
    with pytest.raises(SelectionAttributionError, match="quote-backed"):
        replace(sessions()[1], quote_backed=False)
    with pytest.raises(SelectionAttributionError, match="receipts must be distinct"):
        replace(sessions()[1], control_decision_sha256=sessions()[1].selector_decision_sha256)


def test_missing_sessions_predeclaration_and_promotion_fail_closed():
    gap = tuple(row for row in sessions() if row.ordinal != 9)
    with pytest.raises(SelectionAttributionError, match="consecutive"):
        report(gap)
    with pytest.raises(SelectionAttributionError, match="before policy freeze"):
        report(cfg=config(predeclared_at=FROZEN + timedelta(days=1)))
    with pytest.raises(SelectionAttributionError, match="trial number"):
        report(cfg=config(trial_number=6))

