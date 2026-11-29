"""Frozen-ranking rebalance-delay and liquidity-cap ablation scenarios."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import cast


class DelayedRebalanceError(ValueError):
    """Invalid frozen decision cohort or execution-delay inputs."""


@dataclass(frozen=True, slots=True)
class RankedRebalanceCandidate:
    instrument_id: str
    rank: int
    target_notional_inr: float
    forward_gross_return: float
    visible_capacity_by_delay_inr: tuple[float, ...]
    execution_cost_bps_by_delay: tuple[float, ...]


def evaluate_delayed_rebalances(*, universe_id: str, ranking_sha256: str,
                                source_snapshot_sha256: str,
                                candidates: tuple[RankedRebalanceCandidate, ...],
                                delays_in_sessions: tuple[int, ...]) -> dict[str, object]:
    """Apply fixed decision-time ranks to later liquidity caps without reranking.

    Forward returns are ex-post scoring outcomes and do not affect selection/order. The
    caller supplies capacity and costs for each delay in the same order as ``delays``.
    """
    if (not universe_id.strip() or len(ranking_sha256) != 64
            or any(c not in "0123456789abcdef" for c in ranking_sha256)
            or len(source_snapshot_sha256) != 64
            or any(c not in "0123456789abcdef" for c in source_snapshot_sha256)):
        raise DelayedRebalanceError("frozen universe and source/ranking SHA-256 identities are required")
    if not candidates or not delays_in_sessions:
        raise DelayedRebalanceError("ranked candidates and delay scenarios are required")
    if (any(type(delay) is not int or delay < 0 for delay in delays_in_sessions)
            or len(set(delays_in_sessions)) != len(delays_in_sessions)):
        raise DelayedRebalanceError("delay sessions must be unique non-negative integers")
    n_delay = len(delays_in_sessions)
    if len({row.instrument_id for row in candidates}) != len(candidates):
        raise DelayedRebalanceError("candidate instruments must be unique")
    if sorted(row.rank for row in candidates) != list(range(1, len(candidates) + 1)):
        raise DelayedRebalanceError("decision-time ranks must be contiguous and unique")
    if any(not row.instrument_id.strip() or not math.isfinite(row.target_notional_inr)
           or row.target_notional_inr <= 0 or not math.isfinite(row.forward_gross_return)
           or row.forward_gross_return <= -1
           or len(row.visible_capacity_by_delay_inr) != n_delay
           or len(row.execution_cost_bps_by_delay) != n_delay
           or any(not math.isfinite(value) or value < 0 for value in row.visible_capacity_by_delay_inr)
           or any(not math.isfinite(value) or value < 0 for value in row.execution_cost_bps_by_delay)
           for row in candidates):
        raise DelayedRebalanceError("candidate targets, returns, capacities and costs must align and be valid")
    ordered = tuple(sorted(candidates, key=lambda row: row.rank))
    universe = [row.instrument_id for row in ordered]
    canonical_ranking = hashlib.sha256(json.dumps(
        [{"instrument_id": row.instrument_id, "rank": row.rank} for row in ordered],
        sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    if canonical_ranking != ranking_sha256:
        raise DelayedRebalanceError("ranking hash does not match the supplied frozen decision-time ranking")
    scenarios = []
    for index, delay in enumerate(delays_in_sessions):
        rows = []
        for candidate in ordered:
            capacity = candidate.visible_capacity_by_delay_inr[index]
            filled = min(candidate.target_notional_inr, capacity)
            gross = filled * candidate.forward_gross_return
            cost = filled * candidate.execution_cost_bps_by_delay[index] / 10_000
            rows.append({"instrument_id": candidate.instrument_id,
                         "decision_time_rank": candidate.rank,
                         "target_notional_inr": candidate.target_notional_inr,
                         "visible_capacity_inr": capacity, "filled_notional_inr": filled,
                         "missed_notional_inr": candidate.target_notional_inr - filled,
                         "gross_pnl_inr": gross, "execution_cost_inr": cost,
                         "net_pnl_inr": gross - cost})
        filled_total = sum(min(candidate.target_notional_inr,
                               candidate.visible_capacity_by_delay_inr[index]) for candidate in ordered)
        missed_total = sum(candidate.target_notional_inr - min(
            candidate.target_notional_inr, candidate.visible_capacity_by_delay_inr[index])
                           for candidate in ordered)
        gross_total = sum(min(candidate.target_notional_inr,
                              candidate.visible_capacity_by_delay_inr[index])
                          * candidate.forward_gross_return for candidate in ordered)
        cost_total = sum(min(candidate.target_notional_inr,
                             candidate.visible_capacity_by_delay_inr[index])
                         * candidate.execution_cost_bps_by_delay[index] / 10_000
                         for candidate in ordered)
        scenarios.append({"delay_sessions": delay,
                          "universe_id": universe_id,
                          "universe_sha256": hashlib.sha256(json.dumps(
                              universe, separators=(",", ":")).encode()).hexdigest(),
                          "ranking_sha256": canonical_ranking,
                          "selected_instrument_order": universe,
                          "filled_notional_inr": filled_total,
                          "missed_notional_inr": missed_total,
                          "gross_pnl_inr": gross_total,
                          "execution_cost_inr": cost_total,
                          "net_pnl_inr": gross_total - cost_total,
                          "candidates": rows})
    body: dict[str, object] = {"schema": "fb.delayed-rebalance-ablation.v1",
                               "universe_id": universe_id,
                               "source_snapshot_sha256": source_snapshot_sha256,
                               "ranking_sha256": canonical_ranking,
                               "universe_sha256": scenarios[0]["universe_sha256"],
                               "ranking_and_universe_frozen_across_delays": all(
                                   cast(str, row["ranking_sha256"]) == canonical_ranking
                                   and cast(str, row["universe_sha256"])
                                   == cast(str, scenarios[0]["universe_sha256"])
                                   and cast(list[str], row["selected_instrument_order"]) == universe
                                   for row in scenarios),
                               "scenarios": scenarios,
                               "limitations": ["FORWARD_RETURNS_ARE_EX_POST_SCORING_ONLY",
                                               "CAPACITY_AND_COST_PATHS_ARE_CALLER_SUPPLIED",
                                               "NO_RERANKING_OR_UNIVERSE_REFRESH_IS_PERMITTED"]}
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return body
