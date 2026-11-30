"""Matched risk-budgeted momentum, volatility-targeted, and robust MV baselines."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass


class RiskBaselineError(ValueError):
    """Invalid frozen baseline observation or policy configuration."""


@dataclass(frozen=True, slots=True)
class RiskBaselineSnapshot:
    as_of_id: str
    dataset_sha256: str
    cost_model_sha256: str
    asset_ids: tuple[str, ...]
    momentum: tuple[float, ...]
    expected_returns: tuple[float, ...]
    return_uncertainty: tuple[float, ...]
    volatility: tuple[float, ...]
    transaction_costs: tuple[float, ...]
    covariance: tuple[tuple[float, ...], ...]


@dataclass(frozen=True, slots=True)
class RiskBaselineConfig:
    maximum_invested_fraction: float = 0.8
    maximum_name_fraction: float = 0.25
    target_volatility: float = 0.15
    risk_aversion: float = 4.0
    uncertainty_multiplier: float = 1.0
    iterations: int = 500


@dataclass(frozen=True, slots=True)
class RiskBaselineDecision:
    baseline_id: str
    as_of_id: str
    snapshot_sha256: str
    weights: tuple[tuple[str, float], ...]
    cash_weight: float
    forecast_volatility: float
    expected_net_return: float
    objective_value: float
    report_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False


BASELINE_IDS = ("RISK_BUDGETED_CASH_MOMENTUM", "VOLATILITY_TARGETED", "ROBUST_MEAN_VARIANCE")


def evaluate_risk_baseline_suite(snapshot: RiskBaselineSnapshot, *,
                                 config: RiskBaselineConfig = RiskBaselineConfig()
                                 ) -> tuple[RiskBaselineDecision, ...]:
    """Evaluate all three deterministic policies on one exact frozen snapshot."""
    _validate(snapshot, config)
    count = len(snapshot.asset_ids)
    net_alpha = tuple(snapshot.expected_returns[i] - snapshot.transaction_costs[i]
                      for i in range(count))
    robust_alpha = tuple(max(0.0, net_alpha[i] - config.uncertainty_multiplier * snapshot.return_uncertainty[i])
                         for i in range(count))

    momentum_score = tuple(max(0.0, snapshot.momentum[i] - snapshot.transaction_costs[i])
                           / snapshot.volatility[i] for i in range(count))
    momentum_raw = _normalize_capped(momentum_score, config.maximum_invested_fraction,
                                     config.maximum_name_fraction)
    momentum_weights = _target_vol_scale(momentum_raw, snapshot.covariance, config.target_volatility,
                                         config.maximum_invested_fraction, config.maximum_name_fraction)

    inverse_vol = tuple(1.0 / value for value in snapshot.volatility)
    volatility_raw = _normalize_capped(inverse_vol, config.maximum_invested_fraction,
                                       config.maximum_name_fraction)
    volatility_weights = _target_vol_scale(volatility_raw, snapshot.covariance, config.target_volatility,
                                           config.maximum_invested_fraction, config.maximum_name_fraction)

    robust_weights = _robust_mean_variance(snapshot.covariance, robust_alpha, config)
    decisions = []
    for baseline_id, weights in zip(BASELINE_IDS,
                                    (momentum_weights, volatility_weights, robust_weights), strict=True):
        expected = math.fsum(weight * alpha for weight, alpha in zip(weights, net_alpha, strict=True))
        forecast_vol = math.sqrt(max(0.0, _quadratic(weights, snapshot.covariance)))
        variance = max(0.0, _quadratic(weights, snapshot.covariance))
        objective = expected - config.risk_aversion * variance if baseline_id == "ROBUST_MEAN_VARIANCE" else expected
        weights_by_asset = tuple(zip(snapshot.asset_ids, weights, strict=True))
        body = {"schema": "fb.learning.risk_baseline_decision.v1", "baseline_id": baseline_id,
                "as_of_id": snapshot.as_of_id, "snapshot_sha256": _snapshot_hash(snapshot),
                "weights": weights_by_asset, "cash_weight": 1.0 - math.fsum(weights),
                "forecast_volatility": forecast_vol, "expected_net_return": expected,
                "objective_value": objective, "cost_model_sha256": snapshot.cost_model_sha256}
        digest = _digest(body)
        decisions.append(RiskBaselineDecision(baseline_id, snapshot.as_of_id,
            _snapshot_hash(snapshot), weights_by_asset, 1.0 - math.fsum(weights),
            forecast_vol, expected, objective, digest))
    return tuple(decisions)


def _validate(snapshot: RiskBaselineSnapshot, config: RiskBaselineConfig) -> None:
    if not isinstance(snapshot, RiskBaselineSnapshot) or not isinstance(config, RiskBaselineConfig):
        raise RiskBaselineError("typed frozen snapshot and baseline configuration are required")
    for name, digest in (("dataset", snapshot.dataset_sha256), ("cost model", snapshot.cost_model_sha256)):
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise RiskBaselineError(f"{name} identity must be lowercase SHA-256")
    n = len(snapshot.asset_ids)
    vectors = (snapshot.momentum, snapshot.expected_returns, snapshot.return_uncertainty,
               snapshot.volatility, snapshot.transaction_costs)
    if (not isinstance(snapshot.as_of_id, str) or not snapshot.as_of_id.strip()
            or not isinstance(snapshot.asset_ids, tuple) or n == 0
            or len(set(snapshot.asset_ids)) != n
            or any(not isinstance(asset, str) or not asset.strip() for asset in snapshot.asset_ids)
            or any(not isinstance(vector, tuple) or len(vector) != n for vector in vectors)):
        raise RiskBaselineError("snapshot identities and all aligned asset vectors are required")
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
           for vector in vectors for value in vector):
        raise RiskBaselineError("snapshot inputs must be finite numbers")
    if any(value < 0 for value in snapshot.return_uncertainty + snapshot.transaction_costs):
        raise RiskBaselineError("uncertainty and costs must be nonnegative")
    if any(value <= 0 for value in snapshot.volatility):
        raise RiskBaselineError("asset volatilities must be positive")
    if (not isinstance(snapshot.covariance, tuple) or len(snapshot.covariance) != n
            or any(not isinstance(row, tuple) or len(row) != n for row in snapshot.covariance)
            or any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                   for row in snapshot.covariance for value in row)):
        raise RiskBaselineError("covariance matrix dimensions and finite values must match assets")
    for i in range(n):
        if snapshot.covariance[i][i] <= 0:
            raise RiskBaselineError("covariance diagonal must be positive")
        for j in range(n):
            if not math.isclose(snapshot.covariance[i][j], snapshot.covariance[j][i], abs_tol=1e-10):
                raise RiskBaselineError("covariance matrix must be symmetric")
    _require_positive_semidefinite(snapshot.covariance)
    if any(not isinstance(value, (int, float)) or not math.isfinite(value) for value in (
            config.maximum_invested_fraction, config.maximum_name_fraction, config.target_volatility,
            config.risk_aversion, config.uncertainty_multiplier)):
        raise RiskBaselineError("baseline parameters must be finite")
    if (not 0 < config.maximum_invested_fraction <= 1 or not 0 < config.maximum_name_fraction <= 1
            or config.target_volatility <= 0 or config.risk_aversion < 0 or config.uncertainty_multiplier < 0
            or type(config.iterations) is not int or config.iterations < 1):
        raise RiskBaselineError("baseline parameters are outside valid bounds")


def _normalize_capped(scores: tuple[float, ...], invested_cap: float, name_cap: float) -> tuple[float, ...]:
    total = math.fsum(scores)
    if total <= 0:
        return tuple(0.0 for _ in scores)
    weights = [min(name_cap, invested_cap * score / total) for score in scores]
    # Redistribute residual across uncapped names without exceeding the invested cap.
    for _ in range(len(weights)):
        residual = invested_cap - math.fsum(weights)
        eligible = [i for i, score in enumerate(scores) if score > 0 and weights[i] < name_cap]
        if residual <= 1e-12 or not eligible:
            break
        eligible_total = math.fsum(scores[i] for i in eligible)
        for i in eligible:
            weights[i] = min(name_cap, weights[i] + residual * scores[i] / eligible_total)
    return tuple(weights)


def _target_vol_scale(weights: tuple[float, ...], covariance: tuple[tuple[float, ...], ...],
                      target: float, cap: float, name_cap: float) -> tuple[float, ...]:
    current = math.sqrt(max(0.0, _quadratic(weights, covariance)))
    if current <= 0:
        return tuple(0.0 for _ in weights)
    factor = min(target / current, cap / max(math.fsum(weights), 1e-15))
    return _project_simplex(tuple(weight * factor for weight in weights), cap, name_cap)


def _robust_mean_variance(covariance: tuple[tuple[float, ...], ...],
                          alpha: tuple[float, ...], config: RiskBaselineConfig) -> tuple[float, ...]:
    n = len(alpha)
    row_bound = max(math.fsum(abs(value) for value in row) for row in covariance)
    step = 1.0 / max(config.risk_aversion * row_bound, 1e-8)
    weights = tuple(0.0 for _ in alpha)
    for _ in range(config.iterations):
        gradient = tuple(alpha[i] - config.risk_aversion * math.fsum(
            covariance[i][j] * weights[j] for j in range(n)) for i in range(n))
        weights = _project_simplex(tuple(weights[i] + step * gradient[i] for i in range(n)),
                                   config.maximum_invested_fraction,
                                   config.maximum_name_fraction)
    return weights


def _project_simplex(values: tuple[float, ...], cap: float, name_cap: float) -> tuple[float, ...]:
    target = min(cap, len(values) * name_cap)

    def clipped_total(threshold: float) -> float:
        return math.fsum(min(name_cap, max(0.0, value - threshold)) for value in values)

    if clipped_total(0.0) <= target:
        return tuple(min(name_cap, max(0.0, value)) for value in values)
    low, high = min(values) - target, max(values)
    for _ in range(80):
        middle = (low + high) / 2.0
        if clipped_total(middle) > target:
            low = middle
        else:
            high = middle
    threshold = (low + high) / 2.0
    return tuple(min(name_cap, max(0.0, value - threshold)) for value in values)


def _quadratic(weights: tuple[float, ...], matrix: tuple[tuple[float, ...], ...]) -> float:
    return math.fsum(weights[i] * matrix[i][j] * weights[j]
                     for i in range(len(weights)) for j in range(len(weights)))


def _require_positive_semidefinite(matrix: tuple[tuple[float, ...], ...]) -> None:
    size = len(matrix)
    lower = [[0.0] * size for _ in range(size)]
    tolerance = 1e-10
    for i in range(size):
        for j in range(i + 1):
            residual = matrix[i][j] - math.fsum(lower[i][k] * lower[j][k] for k in range(j))
            if i == j:
                if residual < -tolerance:
                    raise RiskBaselineError("covariance matrix must be positive semidefinite")
                lower[i][j] = math.sqrt(max(0.0, residual))
            elif lower[j][j] > tolerance:
                lower[i][j] = residual / lower[j][j]
            elif abs(residual) > tolerance:
                raise RiskBaselineError("covariance matrix must be positive semidefinite")


def _snapshot_hash(snapshot: RiskBaselineSnapshot) -> str:
    return _digest({"as_of_id": snapshot.as_of_id, "dataset_sha256": snapshot.dataset_sha256,
                    "cost_model_sha256": snapshot.cost_model_sha256,
                    "asset_ids": snapshot.asset_ids, "momentum": snapshot.momentum,
                    "expected_returns": snapshot.expected_returns,
                    "return_uncertainty": snapshot.return_uncertainty,
                    "volatility": snapshot.volatility, "transaction_costs": snapshot.transaction_costs,
                    "covariance": snapshot.covariance})


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


__all__ = ["BASELINE_IDS", "RiskBaselineConfig", "RiskBaselineDecision", "RiskBaselineError",
           "RiskBaselineSnapshot", "evaluate_risk_baseline_suite"]
