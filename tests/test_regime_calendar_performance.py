from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

from financial_brain.evaluation.regime_calendar_performance import (
    FrozenRegimeCalendarPolicy,
    RegimeNetSession,
    RegimePerformanceError,
    evaluate_regime_calendar_performance,
)


CLASSIFIER = "a" * 64
CALENDAR = "b" * 64
SOURCE = "c" * 64


def sample():
    dates = tuple(date(2026, month, day) for month in range(1, 13) for day in (2, 15))
    policy = FrozenRegimeCalendarPolicy(
        "frozen-regime-window-v1", datetime(2025, 12, 1, tzinfo=timezone.utc),
        date(2026, 1, 1), date(2027, 1, 1), dates, ("RANGE", "TREND"),
        CLASSIFIER, CALENDAR, minimum_sessions_per_regime=6, block_months=3,
        minimum_calendar_blocks=4, maximum_single_session_positive_share=0.50,
        maximum_calendar_block_positive_share=0.60,
    )
    rows = tuple(RegimeNetSession(
        session_date=day,
        regime="RANGE" if day.month % 2 else "TREND",
        regime_classifier_sha256=CLASSIFIER,
        net_return_after_costs=0.001,
        source_sha256=SOURCE,
    ) for day in dates)
    return policy, rows


def test_reports_net_performance_by_frozen_regime_and_nonoverlapping_calendar_blocks():
    policy, rows = sample()
    report = evaluate_regime_calendar_performance(policy=policy, sessions=rows)
    assert report["status"] == "DISTRIBUTED_ACROSS_REGIMES_AND_BLOCKS"
    assert report["session_count"] == 24
    assert report["calendar_block_count"] == 4
    assert set(report["by_regime"]) == {"RANGE", "TREND"}
    assert [row["block_id"] for row in report["by_calendar_block"]] == [
        "2026-01", "2026-04", "2026-07", "2026-10"]
    assert report["promotion_authorized"] is False
    assert report["source_authentication"] == "CALLER_SUPPLIED_HASHES_NOT_AUTHENTICATED_HERE"
    assert len(report["report_sha256"]) == 64


def test_single_day_or_calendar_block_concentration_fails_the_robustness_label():
    policy, rows = sample()
    concentrated = (replace(rows[0], net_return_after_costs=0.10),) + rows[1:]
    report = evaluate_regime_calendar_performance(policy=policy, sessions=concentrated)
    assert report["status"] == "CONCENTRATED_OR_REGIME_FRAGILE"
    assert "SINGLE_SESSION_CONCENTRATION" in report["reasons"]


def test_nonpositive_regime_prevents_broad_profit_claim():
    policy, rows = sample()
    mixed = tuple(replace(row, net_return_after_costs=-0.0015)
                  if row.regime == "RANGE" else replace(row, net_return_after_costs=0.003)
                  for row in rows)
    report = evaluate_regime_calendar_performance(policy=policy, sessions=mixed)
    assert report["status"] == "CONCENTRATED_OR_REGIME_FRAGILE"
    assert report["nonpositive_regimes"] == ["RANGE"]


def test_underpowered_regime_is_insufficient_evidence_not_a_pass():
    policy, rows = sample()
    one_regime = tuple(replace(row, regime="RANGE") for row in rows)
    report = evaluate_regime_calendar_performance(policy=policy, sessions=one_regime)
    assert report["status"] == "INSUFFICIENT_EVIDENCE"
    assert report["underpowered_regimes"] == ["TREND"]


def test_frozen_calendar_coverage_rejects_missing_or_duplicate_session():
    policy, rows = sample()
    with pytest.raises(RegimePerformanceError, match="coverage mismatch"):
        evaluate_regime_calendar_performance(policy=policy, sessions=rows[:-1])
    with pytest.raises(RegimePerformanceError, match="exactly one"):
        evaluate_regime_calendar_performance(policy=policy, sessions=rows + (rows[0],))


def test_labels_and_returns_must_match_frozen_provenance_and_be_finite():
    policy, rows = sample()
    mismatch = (replace(rows[0], regime_classifier_sha256="d" * 64),) + rows[1:]
    with pytest.raises(RegimePerformanceError, match="frozen classifier"):
        evaluate_regime_calendar_performance(policy=policy, sessions=mismatch)
    invalid_return = (replace(rows[0], net_return_after_costs=float("nan")),) + rows[1:]
    with pytest.raises(RegimePerformanceError, match="finite"):
        evaluate_regime_calendar_performance(policy=policy, sessions=invalid_return)
