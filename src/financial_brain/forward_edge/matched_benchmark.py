"""Net strategy comparison that refuses alpha claims without matched exposures."""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

from .evidence_stats import newey_west_se


class MatchedBenchmarkError(ValueError):
    """Invalid strategy/benchmark return series or exposure description."""


def compare_matched_benchmark(*, benchmark_id: str,
                              strategy_net_returns: Sequence[float],
                              benchmark_net_returns: Sequence[float],
                              strategy_beta: float, benchmark_beta: float,
                              strategy_gross_leverage: float, benchmark_gross_leverage: float,
                              strategy_turnover: float, benchmark_turnover: float,
                              strategy_sector_weights: Mapping[str, float],
                              benchmark_sector_weights: Mapping[str, float],
                              strategy_cash_fraction: float,
                              benchmark_cash_fraction: float,
                              strategy_factor_loadings: Mapping[str, float],
                              benchmark_factor_loadings: Mapping[str, float],
                              strategy_expected_shortfall_95: float,
                              benchmark_expected_shortfall_95: float,
                              strategy_risk_basis: str,
                              benchmark_risk_basis: str,
                              strategy_capital_basis_inr: float,
                              benchmark_capital_basis_inr: float,
                              beta_tolerance: float = 0.10,
                              leverage_tolerance: float = 0.10,
                              turnover_relative_tolerance: float = 0.20,
                              sector_weight_tolerance: float = 0.05,
                              cash_fraction_tolerance: float = 0.05,
                              factor_loading_tolerance: float = 0.10,
                              tail_risk_relative_tolerance: float = 0.10,
                              capital_relative_tolerance: float = 0.05,
                              hac_lags: int = 5) -> dict[str, object]:
    """Compare net daily returns only when market, cash, risk, factor and turnover match.

    Returns must be session-aligned and include all cash days. The benchmark return series
    must already represent the matching control portfolio; this function checks the supplied
    exposure match, but cannot establish benchmark construction or source provenance.
    """
    if not benchmark_id.strip():
        raise MatchedBenchmarkError("benchmark ID is required")
    if len(strategy_net_returns) != len(benchmark_net_returns) or len(strategy_net_returns) < 2:
        raise MatchedBenchmarkError("aligned strategy and benchmark need at least two daily returns")
    mappings = (strategy_sector_weights, benchmark_sector_weights,
                strategy_factor_loadings, benchmark_factor_loadings)
    if any(not isinstance(key, str) or not key.strip()
           for mapping in mappings for key in mapping):
        raise MatchedBenchmarkError("sector and factor exposure keys must be nonempty strings")
    values = [*strategy_net_returns, *benchmark_net_returns, strategy_beta, benchmark_beta,
              strategy_gross_leverage, benchmark_gross_leverage, strategy_turnover,
              benchmark_turnover, beta_tolerance, leverage_tolerance,
              turnover_relative_tolerance, sector_weight_tolerance,
              strategy_cash_fraction, benchmark_cash_fraction,
              strategy_expected_shortfall_95, benchmark_expected_shortfall_95,
              strategy_capital_basis_inr, benchmark_capital_basis_inr,
              cash_fraction_tolerance, factor_loading_tolerance,
              tail_risk_relative_tolerance, capital_relative_tolerance,
              *strategy_sector_weights.values(), *benchmark_sector_weights.values(),
              *strategy_factor_loadings.values(), *benchmark_factor_loadings.values()]
    if any(not math.isfinite(float(value)) for value in values):
        raise MatchedBenchmarkError("returns, exposures and tolerances must be finite")
    if any(value <= -1 for value in (*strategy_net_returns, *benchmark_net_returns)):
        raise MatchedBenchmarkError("a daily return cannot be -100% or lower")
    if (min(strategy_gross_leverage, benchmark_gross_leverage,
            strategy_turnover, benchmark_turnover, beta_tolerance,
            leverage_tolerance, turnover_relative_tolerance, sector_weight_tolerance,
            cash_fraction_tolerance, factor_loading_tolerance,
            tail_risk_relative_tolerance, capital_relative_tolerance) < 0):
        raise MatchedBenchmarkError("leverage, turnover and tolerances cannot be negative")
    if not 0 <= strategy_cash_fraction <= 1 or not 0 <= benchmark_cash_fraction <= 1:
        raise MatchedBenchmarkError("cash allocation fractions must be in [0, 1]")
    if min(strategy_expected_shortfall_95, benchmark_expected_shortfall_95) < 0:
        raise MatchedBenchmarkError("expected shortfall measures cannot be negative")
    if min(strategy_capital_basis_inr, benchmark_capital_basis_inr) <= 0:
        raise MatchedBenchmarkError("capital bases must be positive")
    if (not isinstance(strategy_risk_basis, str) or not strategy_risk_basis.strip()
            or strategy_risk_basis != benchmark_risk_basis):
        raise MatchedBenchmarkError("strategy and benchmark must use the same explicit risk basis")
    if type(hac_lags) is not int or hac_lags < 0:
        raise MatchedBenchmarkError("HAC lag count must be a nonnegative integer")
    if min(cash_fraction_tolerance, factor_loading_tolerance,
           tail_risk_relative_tolerance, capital_relative_tolerance) < 0:
        raise MatchedBenchmarkError("cash, factor, risk and capital tolerances cannot be negative")
    if any(weight < 0 for weight in (*strategy_sector_weights.values(),
                                     *benchmark_sector_weights.values())):
        raise MatchedBenchmarkError("sector weights cannot be negative")
    sector_keys = set(strategy_sector_weights) | set(benchmark_sector_weights)
    sector_gaps = {key: abs(strategy_sector_weights.get(key, 0.0)
                            - benchmark_sector_weights.get(key, 0.0)) for key in sorted(sector_keys)}
    factor_keys = set(strategy_factor_loadings) | set(benchmark_factor_loadings)
    factor_gaps = {key: abs(strategy_factor_loadings.get(key, 0.0)
                            - benchmark_factor_loadings.get(key, 0.0)) for key in sorted(factor_keys)}
    beta_gap = abs(strategy_beta - benchmark_beta)
    leverage_gap = abs(strategy_gross_leverage - benchmark_gross_leverage)
    turnover_scale = max(abs(strategy_turnover), abs(benchmark_turnover), 1e-12)
    turnover_gap_relative = abs(strategy_turnover - benchmark_turnover) / turnover_scale
    cash_gap = abs(strategy_cash_fraction - benchmark_cash_fraction)
    tail_scale = max(strategy_expected_shortfall_95, benchmark_expected_shortfall_95, 1e-12)
    tail_gap_relative = abs(strategy_expected_shortfall_95
                            - benchmark_expected_shortfall_95) / tail_scale
    capital_scale = max(strategy_capital_basis_inr, benchmark_capital_basis_inr)
    capital_gap_relative = abs(strategy_capital_basis_inr
                                - benchmark_capital_basis_inr) / capital_scale
    reasons = []
    if beta_gap > beta_tolerance:
        reasons.append("MARKET_BETA_MISMATCH")
    if leverage_gap > leverage_tolerance:
        reasons.append("GROSS_LEVERAGE_MISMATCH")
    if turnover_gap_relative > turnover_relative_tolerance:
        reasons.append("TURNOVER_MISMATCH")
    if any(gap > sector_weight_tolerance for gap in sector_gaps.values()):
        reasons.append("SECTOR_MIX_MISMATCH")
    if cash_gap > cash_fraction_tolerance:
        reasons.append("CASH_ALLOCATION_MISMATCH")
    if any(gap > factor_loading_tolerance for gap in factor_gaps.values()):
        reasons.append("FACTOR_TILT_MISMATCH")
    if tail_gap_relative > tail_risk_relative_tolerance:
        reasons.append("TAIL_RISK_MISMATCH")
    if capital_gap_relative > capital_relative_tolerance:
        reasons.append("CAPITAL_BASIS_MISMATCH")

    active = [float(s) - float(b) for s, b in zip(strategy_net_returns, benchmark_net_returns)]
    n = len(active)
    mean_active = sum(active) / n
    effective_lags = min(hac_lags, max(n - 1, 0))
    if n < 3:
        reasons.append("INSUFFICIENT_SESSIONS_FOR_HAC")
        standard_error = None
    else:
        standard_error = newey_west_se(active, effective_lags)
    strategy_total = math.prod(1 + float(value) for value in strategy_net_returns) - 1
    benchmark_total = math.prod(1 + float(value) for value in benchmark_net_returns) - 1
    matched = not reasons
    return {
        "benchmark_id": benchmark_id,
        "sessions": n,
        "strategy_compounded_net_return": strategy_total,
        "benchmark_compounded_net_return": benchmark_total,
        "compounded_active_return": strategy_total - benchmark_total,
        "exposure_match": {
            "status": "MATCHED" if matched else "UNMATCHED",
            "reasons": reasons,
            "beta_gap": beta_gap,
            "gross_leverage_gap": leverage_gap,
            "turnover_relative_gap": turnover_gap_relative,
            "sector_weight_gaps": sector_gaps,
            "cash_allocation_gap": cash_gap,
            "factor_loading_gaps": factor_gaps,
            "tail_risk_relative_gap": tail_gap_relative,
            "capital_basis_relative_gap": capital_gap_relative,
            "risk_basis_match": strategy_risk_basis == benchmark_risk_basis,
        },
        "mean_daily_net_active_return": mean_active if matched else None,
        "daily_net_active_standard_error": standard_error if matched else None,
        "hac_lags": effective_lags,
        "standard_error_method": "NEWEY_WEST_BARTLETT",
        "alpha_claim_allowed_by_exposure_check": matched,
        "limitations": ["benchmark construction and market-data provenance are caller supplied",
                        "factor and downside-risk exposures are caller supplied and need independent validation",
                        "all returns must be net of costs, on the same capital basis, and aligned on identical sessions"],
    }
