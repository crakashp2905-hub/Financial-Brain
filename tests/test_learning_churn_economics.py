from decimal import Decimal

import pytest

from financial_brain.learning.churn_economics import (
    ChurnEconomicsError,
    ChurnScenario,
    compare_realized_churn_costs,
)


def scenario(identifier, gross, costs, orders):
    return ChurnScenario(identifier, Decimal(gross), Decimal(costs), orders, True,
                         ("a" if identifier == "control" else "b") * 64)


def test_matched_market_path_churn_reduces_net_return_only_by_real_costs():
    result = compare_realized_churn_costs(
        control=scenario("control", "0.01", "0.001", 2),
        churn=scenario("churn", "0.01", "0.004", 10),
    )
    assert result.control_net_return == Decimal("0.009")
    assert result.churn_net_return == Decimal("0.006")
    assert result.churn_net_return == result.control_net_return - Decimal("0.003")
    assert result.extra_churn_penalty == 0
    assert result.churn_orders_increased is True
    assert result.costs_make_churn_less_profitable is True
    assert len(result.comparison_sha256) == 64


def test_zero_price_change_high_turnover_policy_loses_net_pnl_to_positive_costs():
    result = compare_realized_churn_costs(
        control=scenario("flat-cash-control", "0", "0", 0),
        churn=scenario("flat-high-turnover", "0", "0.006", 24),
    )
    assert result.matched_gross_return == 0
    assert result.churn_orders_increased is True
    assert result.extra_churn_penalty == 0
    assert result.churn_net_return == Decimal("-0.006")
    assert result.control_net_return == 0
    assert result.costs_make_churn_less_profitable is True


@pytest.mark.parametrize("control, churn, extra, message", [
    (scenario("control", "0.01", "0.001", 2), scenario("churn", "0.01", "0.004", 10),
     "0.001", "arbitrary churn penalty"),
    (scenario("control", "0.01", "0.001", 2), scenario("churn", "0.02", "0.004", 10),
     0, "matched gross return"),
    (scenario("control", "0.01", "0.001", 2), scenario("churn", "0.01", "0.004", 2),
     0, "more completed orders"),
    (scenario("control", "0.01", "0.003", 2), scenario("churn", "0.01", "0.002", 10),
     0, "higher reconciled posted costs"),
])
def test_unmatched_or_manufactured_churn_economics_fail_closed(control, churn, extra, message):
    with pytest.raises(ChurnEconomicsError, match=message):
        compare_realized_churn_costs(control=control, churn=churn, extra_churn_penalty=extra)


def test_unreconciled_or_negative_cost_evidence_is_rejected():
    with pytest.raises(ChurnEconomicsError, match="reconciled"):
        ChurnScenario("bad", Decimal("0"), Decimal("0"), 0, False, "c" * 64)
    with pytest.raises(ChurnEconomicsError, match="non-negative"):
        ChurnScenario("bad", Decimal("0"), Decimal("-0.01"), 0, True, "c" * 64)
