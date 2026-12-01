"""Uncertainty-adjusted portfolio sizing under a hard volatility budget.

The optimizer is a research allocation primitive. All return, covariance, cost,
uncertainty and risk-budget inputs must use one explicitly aligned horizon.
"""
from __future__ import annotations

import math

import numpy as np
from scipy.optimize import minimize


class RiskBudgetOptimizationError(ValueError):
    """Invalid inputs, infeasible limits, or failed constrained optimization."""


def optimize_risk_budget(
    expected_excess: np.ndarray | list[float],
    covariance: np.ndarray | list[list[float]],
    estimation_se: np.ndarray | list[float],
    *,
    risk_budget: float,
    gross_budget: float = 1.0,
    max_weight: float = 0.08,
    previous_weights: np.ndarray | list[float] | None = None,
    turnover_cost: np.ndarray | list[float] | None = None,
    confidence_z: float = 1.645,
    risk_aversion: float = 1.0,
) -> dict[str, object]:
    """Maximize conservative net excess subject to a hard portfolio risk limit.

    The objective uses a lower-confidence expected return ``mu - z * SE``,
    penalizes turnover by the supplied per-unit trading cost, and applies a
    quadratic variance penalty. Risk budget and gross exposure are hard gates.
    Weights are long-only; shorts are handled by the separate feasible-weight
    projection and are not silently inferred here.
    """
    mu = _vector(expected_excess, "expected_excess")
    uncertainty = _vector(estimation_se, "estimation_se")
    n = mu.size
    sigma = np.asarray(covariance, dtype=float)
    if uncertainty.shape != mu.shape or sigma.shape != (n, n):
        raise RiskBudgetOptimizationError("return, uncertainty and covariance dimensions must agree")
    if not np.isfinite(sigma).all():
        raise RiskBudgetOptimizationError("covariance must be finite")
    if not np.allclose(sigma, sigma.T, rtol=0.0, atol=1e-12):
        raise RiskBudgetOptimizationError("covariance must be symmetric")
    if float(np.linalg.eigvalsh(sigma).min()) < -1e-10:
        raise RiskBudgetOptimizationError("covariance must be positive semidefinite")
    if np.any(uncertainty < 0):
        raise RiskBudgetOptimizationError("estimation uncertainty cannot be negative")
    if (not math.isfinite(risk_budget) or risk_budget < 0
            or not math.isfinite(gross_budget) or gross_budget < 0
            or not math.isfinite(max_weight) or max_weight <= 0
            or not math.isfinite(confidence_z) or confidence_z < 0
            or not math.isfinite(risk_aversion) or risk_aversion < 0):
        raise RiskBudgetOptimizationError("risk and allocation limits must be finite and non-negative")
    previous = np.zeros(n) if previous_weights is None else _vector(previous_weights, "previous_weights")
    costs = np.zeros(n) if turnover_cost is None else _vector(turnover_cost, "turnover_cost")
    if previous.shape != mu.shape or costs.shape != mu.shape:
        raise RiskBudgetOptimizationError("previous weights and turnover costs must match return dimension")
    if np.any(previous < 0) or np.any(costs < 0):
        raise RiskBudgetOptimizationError("long-only previous weights and non-negative turnover costs are required")

    conservative = mu - confidence_z * uncertainty

    def objective(x: np.ndarray) -> float:
        weights, turnover = x[:n], x[n:]
        return float(-conservative @ weights
                     + 0.5 * risk_aversion * (weights @ sigma @ weights)
                     + costs @ turnover)

    def gradient(x: np.ndarray) -> np.ndarray:
        weights, _ = x[:n], x[n:]
        return np.r_[-conservative + risk_aversion * (sigma @ weights), costs]

    identity = np.eye(n)
    constraints = [
        {"type": "ineq", "fun": lambda x: gross_budget - x[:n].sum(),
         "jac": lambda x: np.r_[-np.ones(n), np.zeros(n)]},
        {"type": "ineq", "fun": lambda x: risk_budget**2 - x[:n] @ sigma @ x[:n],
         "jac": lambda x: np.r_[-2.0 * sigma @ x[:n], np.zeros(n)]},
        {"type": "ineq", "fun": lambda x: x[n:] - (x[:n] - previous),
         "jac": lambda x: np.hstack([-identity, identity])},
        {"type": "ineq", "fun": lambda x: x[n:] + (x[:n] - previous),
         "jac": lambda x: np.hstack([identity, identity])},
    ]
    initial = np.r_[np.zeros(n), np.abs(previous)]
    result = minimize(objective, initial, jac=gradient,
                      bounds=[(0.0, max_weight)] * n + [(0.0, None)] * n,
                      constraints=constraints, method="SLSQP",
                      options={"maxiter": 500, "ftol": 1e-12})
    if not result.success or not np.isfinite(result.x).all():
        raise RiskBudgetOptimizationError(f"constrained optimizer failed: {result.message}")
    weights = np.asarray(result.x[:n], dtype=float)
    weights[weights < 1e-10] = 0.0
    turnover = np.abs(weights - previous)
    variance = float(weights @ sigma @ weights)
    risk = math.sqrt(max(0.0, variance))
    gross = float(weights.sum())
    if (risk > risk_budget + 1e-8 or gross > gross_budget + 1e-8
            or np.any(weights < -1e-9) or np.any(weights > max_weight + 1e-8)):
        raise RiskBudgetOptimizationError("optimizer returned a portfolio outside hard limits")
    turnover = np.abs(weights - previous)
    expected_net = float(mu @ weights - costs @ turnover)
    conservative_net = float(conservative @ weights - costs @ turnover)
    return {
        "weights": weights,
        "conservative_expected_excess": conservative,
        "expected_net_excess": expected_net,
        "uncertainty_adjusted_net_excess": conservative_net,
        "estimation_uncertainty_penalty": float(confidence_z * uncertainty @ weights),
        "risk": risk,
        "risk_budget": risk_budget,
        "gross_exposure": gross,
        "turnover": float(turnover.sum()),
        "turnover_cost": float(costs @ turnover),
        "risk_aversion": risk_aversion,
        "confidence_z": confidence_z,
        "converged": True,
        "feasible": True,
        "long_only": True,
    }


def _vector(value: np.ndarray | list[float], name: str) -> np.ndarray:
    try:
        result = np.asarray(value, dtype=float)
    except (TypeError, ValueError, OverflowError) as exc:
        raise RiskBudgetOptimizationError(f"{name} must be a finite vector") from exc
    if result.ndim != 1 or result.size == 0 or not np.isfinite(result).all():
        raise RiskBudgetOptimizationError(f"{name} must be a finite non-empty one-dimensional vector")
    return result


__all__ = ["RiskBudgetOptimizationError", "optimize_risk_budget"]
