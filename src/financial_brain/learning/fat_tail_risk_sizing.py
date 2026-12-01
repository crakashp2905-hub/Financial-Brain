"""Scenario-grid position sizing under correlated losses, fat-tail costs and impact."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass


class FatTailSizingError(ValueError):
    """Invalid scenario paths, cost assumptions, or portfolio risk budget."""


@dataclass(frozen=True, slots=True)
class CorrelatedCostScenario:
    scenario_id: str
    dataset_sha256: str
    cost_model_sha256: str
    asset_returns: tuple[float, ...]
    per_asset_costs: tuple[float, ...]
    existing_book_drawdown_fraction: float


@dataclass(frozen=True, slots=True)
class FatTailSizingReport:
    dataset_sha256: str
    cost_model_sha256: str
    selected_size_fraction: float
    maximum_size_fraction: float
    risk_budget_fraction: float
    selected_cvar_loss: float
    feasible_sizes: tuple[tuple[float, float], ...]
    asset_count: int
    scenario_count: int
    scenario_sha256: str
    report_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False


def size_for_correlated_fat_tail_risk(*, weights: tuple[float, ...],
                                      scenarios: tuple[CorrelatedCostScenario, ...],
                                      dataset_sha256: str,
                                      cost_model_sha256: str,
                                      risk_budget_fraction: float,
                                      maximum_size_fraction: float = 1.0,
                                      impact_coefficient: float = 0.0,
                                      tail_probability: float = 0.05,
                                      size_step: float = 0.01) -> FatTailSizingReport:
    """Find largest grid size whose after-cost correlated-book CVaR fits budget."""
    if not isinstance(weights, tuple) or not weights or any(
            isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
            for value in weights):
        raise FatTailSizingError("finite immutable nonempty portfolio weights are required")
    if any(value < 0 for value in weights) or math.fsum(weights) <= 0:
        raise FatTailSizingError("portfolio weights must be nonnegative with positive total exposure")
    if not isinstance(scenarios, tuple) or len(scenarios) < 20:
        raise FatTailSizingError("at least 20 joint scenarios are required for tail sizing")
    for name, digest in (("dataset", dataset_sha256), ("cost model", cost_model_sha256)):
        if not isinstance(digest, str) or len(digest) != 64 or any(
            character not in "0123456789abcdef" for character in digest
        ):
            raise FatTailSizingError(f"{name} identity must be lowercase SHA-256")
    params = (risk_budget_fraction, maximum_size_fraction, impact_coefficient, tail_probability, size_step)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
           for value in params):
        raise FatTailSizingError("risk budget and sizing parameters must be finite")
    if (not 0 < risk_budget_fraction <= 1 or not 0 < maximum_size_fraction <= 1
            or impact_coefficient < 0 or not 0 < tail_probability < 0.5 or not 0 < size_step <= maximum_size_fraction):
        raise FatTailSizingError("risk/sizing parameters are outside valid ranges")
    scenario_ids: set[str] = set()
    for scenario in scenarios:
        if not isinstance(scenario, CorrelatedCostScenario) or not isinstance(scenario.scenario_id, str) or not scenario.scenario_id.strip():
            raise FatTailSizingError("typed named joint scenario records are required")
        if scenario.scenario_id in scenario_ids:
            raise FatTailSizingError("scenario IDs must be unique")
        scenario_ids.add(scenario.scenario_id)
        if scenario.dataset_sha256 != dataset_sha256:
            raise FatTailSizingError("joint scenario dataset identity does not match frozen input")
        if scenario.cost_model_sha256 != cost_model_sha256:
            raise FatTailSizingError("joint scenario cost-model identity does not match frozen model")
        if len(scenario.asset_returns) != len(weights) or len(scenario.per_asset_costs) != len(weights):
            raise FatTailSizingError("every joint scenario must cover the exact same asset vector")
        values = (*scenario.asset_returns, *scenario.per_asset_costs,
                  scenario.existing_book_drawdown_fraction)
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
               for value in values):
            raise FatTailSizingError("scenario returns, costs, and drawdowns must be finite")
        if any(value < -1 for value in scenario.asset_returns) or any(value < 0 for value in scenario.per_asset_costs):
            raise FatTailSizingError("simple returns cannot be below -100% and costs cannot be negative")
        if scenario.existing_book_drawdown_fraction < 0:
            raise FatTailSizingError("existing-book drawdown fraction must be nonnegative")

    steps = int(math.floor(maximum_size_fraction / size_step))
    grid = sorted({round(index * size_step, 12) for index in range(steps + 1)} | {maximum_size_fraction})
    feasible: list[tuple[float, float]] = []

    def portfolio_cvar(size: float) -> float:
        losses: list[float] = []
        for scenario in scenarios:
            gross = size * math.fsum(weight * ret for weight, ret in zip(weights, scenario.asset_returns, strict=True))
            linear_cost = size * math.fsum(weight * cost for weight, cost in zip(weights, scenario.per_asset_costs, strict=True))
            impact_cost = impact_coefficient * size * size
            candidate_net = gross - linear_cost - impact_cost
            losses.append(scenario.existing_book_drawdown_fraction + max(0.0, -candidate_net))
        tail_count = max(1, math.ceil(tail_probability * len(losses)))
        return math.fsum(sorted(losses, reverse=True)[:tail_count]) / tail_count

    for size in grid:
        cvar = portfolio_cvar(size)
        if cvar <= risk_budget_fraction:
            feasible.append((size, cvar))
    selected, selected_cvar = feasible[-1] if feasible else (0.0, portfolio_cvar(0.0))
    scenario_body = [{"scenario_id": row.scenario_id,
                      "dataset_sha256": row.dataset_sha256,
                      "cost_model_sha256": row.cost_model_sha256,
                      "asset_returns": row.asset_returns,
                      "per_asset_costs": row.per_asset_costs,
                      "existing_book_drawdown_fraction": row.existing_book_drawdown_fraction}
                     for row in scenarios]
    scenario_hash = _digest(scenario_body)
    body = {"schema": "fb.learning.fat_tail_risk_sizing.v1",
            "dataset_sha256": dataset_sha256, "cost_model_sha256": cost_model_sha256,
            "weights": weights,
            "scenario_sha256": scenario_hash, "risk_budget_fraction": risk_budget_fraction,
            "maximum_size_fraction": maximum_size_fraction, "impact_coefficient": impact_coefficient,
            "tail_probability": tail_probability, "size_step": size_step,
            "selected_size_fraction": selected, "selected_cvar_loss": selected_cvar,
            "feasible_sizes": feasible, "promotion_authorized": False}
    report_hash = _digest(body)
    return FatTailSizingReport(dataset_sha256, cost_model_sha256, selected,
                               maximum_size_fraction, risk_budget_fraction,
                               selected_cvar, tuple(feasible), len(weights), len(scenarios),
                               scenario_hash, report_hash)


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


__all__ = ["CorrelatedCostScenario", "FatTailSizingError", "FatTailSizingReport",
           "size_for_correlated_fat_tail_risk"]
