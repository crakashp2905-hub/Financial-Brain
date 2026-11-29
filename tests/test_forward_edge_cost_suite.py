from dataclasses import replace

import pytest

from financial_brain.forward_edge.cost_suite import (
    CostSuiteError,
    CostSuiteScenario,
    evaluate_cost_suite,
)


def _scenarios():
    gross = (10.0, -3.0)
    return (
        CostSuiteScenario("best", "OPTIMISTIC", gross, (1.0, 1.0), "optimistic-assumption-v1"),
        CostSuiteScenario("base", "BASE", gross, (2.0, 2.0), "base-assumption-v1"),
        CostSuiteScenario("stress", "STRESSED", gross, (2.0, 3.0), "stress-assumption-v1"),
    )


def test_profitability_gate_uses_stress_not_base_or_optimistic():
    result = evaluate_cost_suite(scenarios=_scenarios())
    assert result["profitability_gate"] == "PASS"  # stressed net is +2 total
    stress = result["scenarios"]["STRESSED"]
    assert stress["net_pnl"] == 2
    assert stress["cost_exceeds_gross_trade_count"] == 1
    assert result["promotion_authorized"] is False
    assert len(result["report_sha256"]) == 64


def test_cost_suite_fails_when_only_base_is_profitable():
    rows = list(_scenarios())
    rows[2] = replace(rows[2], execution_cost=(8.0, 8.0))
    result = evaluate_cost_suite(scenarios=tuple(rows))
    assert result["scenarios"]["BASE"]["net_pnl"] > 0
    assert result["profitability_gate"] == "FAIL"


@pytest.mark.parametrize("mutate, message", [
    (lambda rows: (rows[0], rows[1]), "three identified"),
    (lambda rows: (rows[0], rows[1], replace(rows[2], tier="BASE")), "exactly one"),
    (lambda rows: (rows[0], rows[1], replace(rows[2], gross_pnl=(10.0,))), "aligned"),
    (lambda rows: (rows[0], rows[1], replace(rows[2], gross_pnl=(9.0, -3.0))), "identical"),
    (lambda rows: (rows[0], rows[1], replace(rows[2], execution_cost=(2.0, -1.0))), "nonnegative"),
])
def test_invalid_cost_suite_contract_fails_closed(mutate, message):
    with pytest.raises(CostSuiteError, match=message):
        evaluate_cost_suite(scenarios=mutate(_scenarios()))
