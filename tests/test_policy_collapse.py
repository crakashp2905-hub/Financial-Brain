from __future__ import annotations

import pytest

from financial_brain.learning.policy_collapse import (
    PolicyCollapseError,
    PolicyCollapseThresholds,
    PolicyStep,
    diagnose_policy_collapse,
)


def _steps(actions=None):
    actions = actions or ["HOLD"] * 18 + ["BUY", "SELL"]
    rows = []
    for index, action in enumerate(actions):
        rows.append(PolicyStep(index, action, 100.0, 50.0, 0.05 if action in {"BUY", "SELL"} else 0.0,
                               1.0 if index < 19 else 0.0, 0.0 if index == 19 else 1.0))
    return tuple(rows)


def test_healthy_stream_has_no_collapse_reason():
    rows = tuple(PolicyStep(i, "HOLD" if i % 2 == 0 else "BUY", 100.0, 80.0,
                            0.02, 1.0, 1.0) for i in range(20))
    result = diagnose_policy_collapse(rows)
    assert not result.collapsed
    assert result.reasons == ()


def test_detects_constant_actions_leverage_turnover_and_trade_rate():
    rows = tuple(PolicyStep(i, "BUY", 100.0, 300.0, 0.8, 0.0, 1.0) for i in range(20))
    result = diagnose_policy_collapse(rows)
    assert set(result.reasons) == {"CONSTANT_ACTION_COLLAPSE", "EXCESSIVE_GROSS_LEVERAGE",
                                   "EXCESSIVE_TURNOVER", "EXCESSIVE_TRADE_ACTION_RATE"}


def test_silent_liquidation_requires_explicit_exit_or_reason():
    rows = list(_steps(["HOLD"] * 20))
    rows[-1] = PolicyStep(19, "HOLD", 100.0, 0.0, 0.0, 1.0, 0.0)
    assert "SILENT_LIQUIDATION" in diagnose_policy_collapse(tuple(rows)).reasons
    rows[-1] = PolicyStep(19, "EXIT", 100.0, 0.0, 0.0, 1.0, 0.0)
    assert "SILENT_LIQUIDATION" not in diagnose_policy_collapse(tuple(rows)).reasons
    rows[-1] = PolicyStep(19, "RISK_CLOSE", 100.0, 0.0, 0.0, 1.0, 0.0, "MAX_LOSS")
    assert "SILENT_LIQUIDATION" not in diagnose_policy_collapse(tuple(rows)).reasons


def test_stream_order_and_finite_accounting_are_required():
    with pytest.raises(PolicyCollapseError, match="contiguous"):
        diagnose_policy_collapse(tuple(PolicyStep(i + 1, "HOLD", 100.0, 0.0, 0.0, 0.0, 0.0)
                                       for i in range(20)))
    rows = list(_steps())
    rows[0] = PolicyStep(0, "HOLD", float("nan"), 0.0, 0.0, 0.0, 0.0)
    with pytest.raises(PolicyCollapseError, match="finite"):
        diagnose_policy_collapse(tuple(rows))


def test_minimum_steps_and_thresholds_are_validated():
    with pytest.raises(PolicyCollapseError):
        PolicyCollapseThresholds(minimum_steps=1)
    with pytest.raises(PolicyCollapseError, match="minimum_steps"):
        diagnose_policy_collapse((PolicyStep(0, "HOLD", 100.0, 0.0, 0.0, 0.0, 0.0),))
