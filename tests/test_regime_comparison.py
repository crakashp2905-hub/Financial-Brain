from datetime import datetime, timedelta, timezone
from dataclasses import replace

import pytest

from financial_brain.learning.regime_comparison import (
    RegimeComparisonConfig,
    RegimeComparisonError,
    RegimePolicySession,
    compare_regime_to_global,
)
from financial_brain.learning.trajectory import TransitionEvidence


START = datetime(2026, 1, 1, tzinfo=timezone.utc)
FROZEN = START - timedelta(days=2)
REGIME_HASH = "a" * 64
GLOBAL_HASH = "b" * 64
COST_HASH = "c" * 64
PREREG_HASH = "d" * 64


def config(**changes):
    values = {
        "trial_id": "regime-v-global-v1", "preregistration_sha256": PREREG_HASH,
        "predeclared_at": START - timedelta(days=3), "trial_number": 1,
        "trial_budget": 5, "block_length_sessions": 3,
        "bootstrap_replicates": 500, "confidence_level": 0.95,
        "minimum_sessions": 10, "seed": "frozen-seed",
    }
    values.update(changes)
    return RegimeComparisonConfig(**values)


def sessions(count=12, *, difference=12.0):
    rows = []
    for index in range(count):
        day = index
        global_gross = 20.0 + (index % 3)
        global_cost = 4.0
        regime_cost = 5.0
        regime_gross = global_gross + regime_cost - global_cost + difference
        rows.append(RegimePolicySession(
            session_ordinal=index + 1, session_id=f"nse-session-{index + 1}",
            regime_id="TREND" if index % 2 else "RANGE",
            decided_at=START + timedelta(days=day),
            reward_matured_at=START + timedelta(days=day + 1),
            regime_gross_bps=regime_gross, regime_cost_bps=regime_cost,
            global_gross_bps=global_gross, global_cost_bps=global_cost,
            regime_decision_sha256=f"{index + 1:064x}",
            global_decision_sha256=f"{index + 100:064x}",
            source_event_sha256="e" * 64,
            evidence=TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
            quote_backed=True,
        ))
    return tuple(rows)


def compare(rows, cfg=None, *, frozen_at=FROZEN):
    return compare_regime_to_global(
        rows, regime_policy_sha256=REGIME_HASH, global_policy_sha256=GLOBAL_HASH,
        cost_schedule_sha256=COST_HASH, policy_frozen_at=frozen_at,
        config=cfg or config(),
    )


def test_paired_block_bootstrap_is_deterministic_and_after_cost():
    first = compare(sessions())
    second = compare(sessions())
    assert first.report_sha256 == second.report_sha256
    assert first.mean_paired_difference_bps == pytest.approx(12.0)
    assert first.adjusted_interval_lower_bps > 0
    assert first.conclusion == "REGIME_POLICY_OUTPERFORMS_WITHIN_DECLARED_TRIAL_FAMILY"
    assert first.simultaneous_confidence_level == pytest.approx(0.99)
    assert first.regime_session_counts == {"RANGE": 6, "TREND": 6}
    assert first.promotion_authorized is False


def test_no_edge_and_trial_budget_multiple_testing_remains_inconclusive():
    report = compare(sessions(difference=0.0), config(trial_number=5, trial_budget=5))
    assert report.mean_paired_difference_bps == pytest.approx(0.0)
    assert report.conclusion == "INCONCLUSIVE"
    assert report.simultaneous_confidence_level == pytest.approx(0.99)


def test_trial_must_be_predeclared_and_frozen_before_sessions():
    with pytest.raises(RegimeComparisonError, match="preregistered before policy freeze"):
        compare(sessions(), config(predeclared_at=START))
    with pytest.raises(RegimeComparisonError, match="frozen before the first"):
        compare(sessions(), config(), frozen_at=START + timedelta(seconds=1))


def test_session_gaps_invalid_evidence_and_block_size_fail_closed():
    rows = tuple(replace(row, session_ordinal=row.session_ordinal + 1)
                 if row.session_ordinal >= 6 else row for row in sessions())
    with pytest.raises(RegimeComparisonError, match="omit exchange sessions"):
        compare(rows)
    with pytest.raises(RegimeComparisonError, match="trial number"):
        compare(sessions(), config(trial_number=6, trial_budget=5))
    with pytest.raises(RegimeComparisonError, match="block cannot exceed"):
        compare(sessions(), config(block_length_sessions=13))
