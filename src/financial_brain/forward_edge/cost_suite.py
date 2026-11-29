"""Required optimistic/base/stressed net-P&L suite for candidate evaluation.

This is an evaluation primitive. Integrators must call it before a candidate profitability
claim; passing this report alone never authorizes promotion.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass


class CostSuiteError(ValueError):
    """Invalid or incomparable cost suite inputs."""


@dataclass(frozen=True, slots=True)
class CostSuiteScenario:
    scenario_id: str
    tier: str  # OPTIMISTIC, BASE, STRESSED
    gross_pnl: tuple[float, ...]
    execution_cost: tuple[float, ...]
    evidence_id: str


def evaluate_cost_suite(*, scenarios: tuple[CostSuiteScenario, ...],
                        required_stress_profit: float = 0.0) -> dict[str, object]:
    """Compare aligned per-trade P&L under optimistic, base and stressed costs.

    The defensive gate is based on the highest-cost scenario supplied as STRESSED, never
    on an optimistic/base average. When stress outcomes are not profitable, the report
    fails the profitability gate. Caller is responsible for constructing defensible cost
    assumptions and pinning the corresponding evidence IDs.
    """
    if (len(scenarios) < 3 or not math.isfinite(required_stress_profit)
            or len({row.scenario_id for row in scenarios}) != len(scenarios)
            or any(not row.scenario_id.strip() or not row.evidence_id.strip() for row in scenarios)):
        raise CostSuiteError("three identified scenarios and evidence IDs are required")
    by_tier: dict[str, CostSuiteScenario] = {}
    for row in scenarios:
        if row.tier not in {"OPTIMISTIC", "BASE", "STRESSED"} or row.tier in by_tier:
            raise CostSuiteError("exactly one OPTIMISTIC, BASE and STRESSED scenario is required")
        by_tier[row.tier] = row
        if (not row.gross_pnl or len(row.gross_pnl) != len(row.execution_cost)
                or any(not math.isfinite(value) for value in (*row.gross_pnl, *row.execution_cost))
                or any(cost < 0 for cost in row.execution_cost)):
            raise CostSuiteError("scenario P&L/costs must be aligned, finite, nonempty and costs nonnegative")
    if set(by_tier) != {"OPTIMISTIC", "BASE", "STRESSED"}:
        raise CostSuiteError("exactly one OPTIMISTIC, BASE and STRESSED scenario is required")
    counts = {len(row.gross_pnl) for row in scenarios}
    if len(counts) != 1:
        raise CostSuiteError("all scenarios must use the same trade/session denominator")
    baseline = by_tier["BASE"]
    if any(row.gross_pnl != baseline.gross_pnl for row in scenarios):
        raise CostSuiteError("gross P&L must be identical across cost scenarios")
    totals: dict[str, dict[str, object]] = {}
    for tier in ("OPTIMISTIC", "BASE", "STRESSED"):
        row = by_tier[tier]
        total_gross = sum(row.gross_pnl)
        total_cost = sum(row.execution_cost)
        net = tuple(gross - cost for gross, cost in zip(row.gross_pnl, row.execution_cost, strict=True))
        totals[tier] = {"scenario_id": row.scenario_id, "evidence_id": row.evidence_id,
                        "gross_pnl": total_gross, "execution_cost": total_cost,
                        "net_pnl": sum(net), "trade_count": len(net),
                        "cost_exceeds_gross_trade_count": sum(
                            cost > gross for gross, cost in zip(row.gross_pnl, row.execution_cost, strict=True)),
                        "net_pnl_by_trade": list(net)}
    stress_net = totals["STRESSED"]["net_pnl"]
    gate = isinstance(stress_net, (int, float)) and stress_net > required_stress_profit
    body: dict[str, object] = {"schema": "fb.execution-cost-suite.v1", "scenarios": totals,
                               "required_stress_profit": required_stress_profit,
                               "profitability_gate": "PASS" if gate else "FAIL",
                               "gate_basis": "STRESSED_NET_PNL_ONLY",
                               "promotion_authorized": False,
                               "limitations": ["CALLER_SUPPLIES_COST_ASSUMPTIONS",
                                               "NOT_A_STATISTICAL_EDGE_TEST",
                                               "REPORT_DOES_NOT_AUTHORIZE_PROMOTION"]}
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return body
