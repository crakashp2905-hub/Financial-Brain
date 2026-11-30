import pytest

from financial_brain.forward_edge.risk_allocator import (
    CandidateRisk,
    RiskAllocationPolicy,
    RiskAllocatorError,
    allocate_with_risk_controls,
)


def _candidates():
    return (CandidateRisk("a", "NSE:A", "IT", 0.02, 0.22, 0.09),
            CandidateRisk("b", "NSE:B", "IT", 0.018, 0.20, 0.025),
            CandidateRisk("c", "NSE:C", "BANK", 0.015, 0.14, 0.02))


def _policy(concentration=0.2, cvar=0.5):
    return RiskAllocationPolicy(0.9, 0.5, {"IT": 0.55, "BANK": 0.55},
                                0.14, 0.5, cvar, concentration, step_size=0.02, iterations=1000)


def test_allocation_is_bounded_by_cash_name_sector_and_volatility_limits() -> None:
    corr = ((1.0, 0.6, 0.1), (0.6, 1.0, 0.05), (0.1, 0.05, 1.0))
    result = allocate_with_risk_controls(_candidates(), corr, _policy())
    assert sum(result.weights.values()) <= 0.9 + 1e-10
    assert result.cash_weight >= 0.1 - 1e-10
    assert result.weights["a"] + result.weights["b"] <= 0.55 + 1e-10
    assert max(result.weights.values()) <= 0.5 + 1e-10
    assert result.forecast_portfolio_volatility <= 0.14 + 1e-10
    assert result.weighted_cvar_loss > 0
    assert not result.promotion_allowed


def test_cvar_and_concentration_penalties_change_allocation_deterministically() -> None:
    corr = ((1.0, 0.2, 0.0), (0.2, 1.0, 0.0), (0.0, 0.0, 1.0))
    ordinary = allocate_with_risk_controls(_candidates(), corr, _policy(concentration=0, cvar=0))
    risk_controlled = allocate_with_risk_controls(_candidates(), corr, _policy(concentration=0.2, cvar=0.5))
    assert risk_controlled == allocate_with_risk_controls(_candidates(), corr, _policy(concentration=0.2, cvar=0.5))
    assert risk_controlled.weights["a"] < ordinary.weights["a"]
    ordinary_it_share = ((ordinary.weights["a"] + ordinary.weights["b"])
                         / sum(ordinary.weights.values()))
    controlled_it_share = ((risk_controlled.weights["a"] + risk_controlled.weights["b"])
                           / sum(risk_controlled.weights.values()))
    assert controlled_it_share < ordinary_it_share


def test_unknown_sector_or_invalid_correlation_cannot_be_allocated() -> None:
    with pytest.raises(RiskAllocatorError, match="sector needs"):
        allocate_with_risk_controls(_candidates(), ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
                                    RiskAllocationPolicy(1, 0.5, {"IT": 1}, 0.2, 1, 1, 1))
    with pytest.raises(RiskAllocatorError, match="positive semidefinite"):
        allocate_with_risk_controls(_candidates(), ((1, 1, 1), (1, 1, -1), (1, -1, 1)), _policy())


def test_higher_estimated_risk_never_increases_size_at_fixed_expected_value() -> None:
    """Monotonicity invariant over risk shocks; expected net alpha stays exactly fixed."""
    policy = RiskAllocationPolicy(
        max_invested_fraction=0.9,
        max_single_name_fraction=0.9,
        sector_caps={"IT": 0.9},
        target_portfolio_volatility=0.8,
        volatility_penalty=0.8,
        cvar_penalty=0.6,
        concentration_penalty=0.0,
        step_size=0.005,
        iterations=3000,
    )
    levels = (0.02, 0.05, 0.10, 0.20, 0.40, 0.70)
    for changing_input in ("volatility", "cvar_loss"):
        allocated = []
        for risk in levels:
            volatility = risk if changing_input == "volatility" else 0.10
            cvar_loss = risk if changing_input == "cvar_loss" else 0.10
            candidate = CandidateRisk(
                "fixed-alpha", "NSE:FIXED", "IT", expected_net_alpha=0.08,
                volatility=volatility, cvar_loss=cvar_loss,
            )
            decision = allocate_with_risk_controls((candidate,), ((1.0,),), policy)
            allocated.append(decision.weights["fixed-alpha"])

        assert all(larger_risk <= smaller_risk + 1e-12
                   for smaller_risk, larger_risk in zip(allocated, allocated[1:])), changing_input
