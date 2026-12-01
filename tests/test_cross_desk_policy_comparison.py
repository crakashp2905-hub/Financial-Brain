from dataclasses import replace
from datetime import date, timedelta

import pytest

from financial_brain.evaluation.cross_desk_policy_comparison import (
    POLICY_ARMS,
    CrossDeskPolicyComparisonError,
    PolicySessionOutcome,
    compare_cross_desk_policies,
)


HASHES = {
    "market_data_sha256": "a" * 64,
    "market_calendar_sha256": "b" * 64,
    "cost_schedule_sha256": "c" * 64,
    "risk_policy_sha256": "d" * 64,
    "protocol_sha256": "e" * 64,
}


def _sessions(count=24):
    result = []
    day = date(2026, 1, 1)
    while len(result) < count:
        if day.weekday() < 5:
            result.append(day.isoformat())
        day += timedelta(days=1)
    return result


def _manifest(sessions=None):
    sessions = sessions or _sessions()
    return {
        "cohort_id": "synthetic-cohort-v1",
        "period_start": sessions[0],
        "period_end": sessions[-1],
        "expected_sessions": sessions,
        "capital_basis_inr": "100000",
        **HASHES,
    }


def _outcomes(sessions=None):
    sessions = sessions or _sessions()
    gross_by_arm = {
        "CROSS_DESK_RL": 100,
        "RISK_AWARE_ALLOCATION": 80,
        "COST_AWARE_REBALANCE": 75,
        "PASSIVE_REFERENCE": 60,
    }
    result = []
    for day_index, session in enumerate(sessions):
        market_hash = str(day_index + 1).zfill(64)
        for policy_index, policy in enumerate(POLICY_ARMS):
            cash = day_index == 0 and policy == "PASSIVE_REFERENCE"
            result.append(PolicySessionOutcome(
                session_id=session, policy_id=policy,
                outcome="CASH" if cash else "CLOSED",
                gross_pnl_inr=0 if cash else gross_by_arm[policy],
                execution_cost_inr=0 if cash else 5 + policy_index,
                other_cost_inr=0 if cash else 2,
                turnover_inr=0 if cash else 1000,
                trade_count=0 if cash else 1,
                market_snapshot_sha256=market_hash,
                decision_input_sha256=f"{policy_index + 1:x}" * 64,
                outcome_source_sha256=f"{policy_index + 5:x}" * 64,
                cost_schedule_sha256=HASHES["cost_schedule_sha256"],
                risk_policy_sha256=HASHES["risk_policy_sha256"],
                protocol_sha256=HASHES["protocol_sha256"],
                policy_sha256=f"{policy_index + 9:x}" * 64,
            ))
    return result


def test_matched_comparison_is_cost_net_paired_and_never_promotes():
    report = compare_cross_desk_policies(
        manifest=_manifest(), outcomes=_outcomes(), block_length=3,
        bootstrap_draws=1000, seed=19,
    )
    assert report["complete_matched_matrix"] is True
    assert report["promotion_allowed"] is False
    assert report["live_execution_authorized"] is False
    assert report["policy_arms"]["CROSS_DESK_RL"]["net_pnl_inr"] == 24 * 93
    assert report["policy_arms"]["CROSS_DESK_RL"]["execution_cost_inr"] == 24 * 5
    assert report["policy_arms"]["PASSIVE_REFERENCE"]["cash_sessions"] == 1
    assert len(report["paired_comparisons"]) == 3
    assert all(row["paired_sessions"] == 24 for row in report["paired_comparisons"])
    assert all(row["lower_bound_above_zero"] for row in report["paired_comparisons"])
    assert report["report_sha256"] == compare_cross_desk_policies(
        manifest=_manifest(), outcomes=_outcomes(), block_length=3,
        bootstrap_draws=1000, seed=19,
    )["report_sha256"]


def test_unresolved_missing_or_extra_rows_block_inference():
    rows = _outcomes()
    with pytest.raises(CrossDeskPolicyComparisonError, match="matrix differs"):
        compare_cross_desk_policies(manifest=_manifest(), outcomes=rows[:-1])
    rows[0] = replace(rows[0], outcome="UNRESOLVED")
    with pytest.raises(CrossDeskPolicyComparisonError, match="unresolved outcomes"):
        compare_cross_desk_policies(manifest=_manifest(), outcomes=rows)


def test_market_snapshot_and_policy_version_must_be_shared_and_frozen():
    rows = _outcomes()
    rows[1] = replace(rows[1], market_snapshot_sha256="f" * 64)
    with pytest.raises(CrossDeskPolicyComparisonError, match="same market snapshot"):
        compare_cross_desk_policies(manifest=_manifest(), outcomes=rows)
    rows = _outcomes()
    rows[-1] = replace(rows[-1], policy_sha256="f" * 64)
    with pytest.raises(CrossDeskPolicyComparisonError, match="frozen across"):
        compare_cross_desk_policies(manifest=_manifest(), outcomes=rows)
    rows = _outcomes()
    rows[0] = replace(rows[0], cost_schedule_sha256="f" * 64)
    with pytest.raises(CrossDeskPolicyComparisonError, match="frozen cost schedule"):
        compare_cross_desk_policies(manifest=_manifest(), outcomes=rows)


def test_cash_days_and_short_cohorts_cannot_fake_performance_evidence():
    rows = _outcomes()
    rows[0] = replace(rows[0], outcome="CASH")
    with pytest.raises(CrossDeskPolicyComparisonError, match="CASH rows"):
        compare_cross_desk_policies(manifest=_manifest(), outcomes=rows)
    sessions = _sessions(8)
    report = compare_cross_desk_policies(
        manifest=_manifest(sessions), outcomes=_outcomes(sessions),
        block_length=3, bootstrap_draws=1000,
    )
    assert all(row["simultaneous_confidence_interval"] is None
               and not row["lower_bound_above_zero"] for row in report["paired_comparisons"])
