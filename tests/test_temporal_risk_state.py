from __future__ import annotations

from datetime import date, timedelta

import pytest

from financial_brain.learning.temporal_risk_state import (
    EquitySession,
    TemporalRiskStateError,
    build_temporal_risk_state,
    temporal_risk_policy_state_before,
)


def _sessions(values):
    start = date(2026, 1, 1)
    return tuple(EquitySession(i, start + timedelta(days=i), equity, pnl)
                 for i, (equity, pnl) in enumerate(values))


def test_state_tracks_drawdown_loss_streak_and_remaining_budget_causally():
    report = build_temporal_risk_state(_sessions([
        (100_000, 1000), (98_000, -2000), (96_000, -2000),
        (97_000, 1000), (101_000, 4000),
    ]), risk_budget_fraction_of_peak=0.05)
    rows = report.observations
    assert [row.drawdown_fraction for row in rows] == pytest.approx([0, .02, .04, .03, 0])
    assert [row.consecutive_loss_sessions for row in rows] == [0, 1, 2, 0, 0]
    assert [row.remaining_risk_budget_fraction for row in rows] == pytest.approx([1, .6, .2, .4, 1])
    assert [row.remaining_risk_budget_amount for row in rows] == pytest.approx([5000, 3000, 1000, 2000, 5050])
    assert report.research_only and not report.promotion_authorized


def test_current_observation_does_not_use_future_equity_or_pnl():
    prefix = _sessions([(100_000, 0), (99_000, -1000)])
    full = _sessions([(100_000, 0), (99_000, -1000), (120_000, 21_000)])
    first = build_temporal_risk_state(prefix, risk_budget_fraction_of_peak=.1)
    second = build_temporal_risk_state(full, risk_budget_fraction_of_peak=.1)
    assert first.observations == second.observations[:2]


def test_policy_state_uses_only_the_prior_completed_observation():
    prefix = build_temporal_risk_state(_sessions([(100_000, 0), (98_000, -2000)]),
                                       risk_budget_fraction_of_peak=.05)
    extended = build_temporal_risk_state(_sessions([
        (100_000, 0), (98_000, -2000), (120_000, 22_000),
    ]), risk_budget_fraction_of_peak=.05)
    decision_date = date(2026, 1, 3)
    assert temporal_risk_policy_state_before("market-state-7", prefix,
                                             decision_date=decision_date) == (
        temporal_risk_policy_state_before("market-state-7", extended,
                                          decision_date=decision_date)
    )
    encoded = temporal_risk_policy_state_before("market-state-7", prefix,
                                                decision_date=decision_date)
    assert '"drawdown_fraction":0.02' in encoded
    assert '"consecutive_loss_sessions":1' in encoded
    assert '"remaining_risk_budget_fraction":0.6' in encoded
    with pytest.raises(TemporalRiskStateError, match="prior-session"):
        temporal_risk_policy_state_before("market-state-7", prefix,
                                          decision_date=date(2026, 1, 1))


def test_invalid_chronology_financial_values_and_budget_fail_closed():
    with pytest.raises(TemporalRiskStateError, match="sequence"):
        build_temporal_risk_state((EquitySession(1, date(2026, 1, 1), 100, 0),),
                                  risk_budget_fraction_of_peak=.1)
    with pytest.raises(TemporalRiskStateError, match="increasing"):
        build_temporal_risk_state((EquitySession(0, date(2026, 1, 2), 100, 0),
                                   EquitySession(1, date(2026, 1, 1), 100, 0)),
                                  risk_budget_fraction_of_peak=.1)
    with pytest.raises(TemporalRiskStateError, match="positive"):
        build_temporal_risk_state(_sessions([(0, 0)]), risk_budget_fraction_of_peak=.1)
    with pytest.raises(TemporalRiskStateError, match="fraction"):
        build_temporal_risk_state(_sessions([(100, 0)]), risk_budget_fraction_of_peak=0)
