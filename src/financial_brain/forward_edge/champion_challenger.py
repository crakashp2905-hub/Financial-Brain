"""Aligned-capital champion/challenger comparison with after-cost family-wise inference (FE-0127)."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date
from typing import Mapping

import numpy as np


class ChampionComparisonError(ValueError):
    """Comparison cohort is incomplete, unaligned or lacks cost provenance."""


@dataclass(frozen=True)
class CostedPnl:
    allocated_capital: float
    gross_pnl: float | None
    slippage: float | None
    fees: float | None
    taxes: float | None
    impact: float | None
    financing: float | None
    other_costs: float | None
    ledger_source_sha256: str
    cost_schedule_sha256: str
    market_snapshot_sha256: str
    refusal_rules_sha256: str
    outcome_status: str = "CLOSED"
    mark_source_sha256: str | None = None

    def __post_init__(self) -> None:
        if not math.isfinite(self.allocated_capital) or self.allocated_capital <= 0:
            raise ChampionComparisonError("allocated capital must be positive")
        if (not isinstance(self.outcome_status, str)
                or self.outcome_status not in {"CLOSED", "CASH", "MARKED_OPEN", "UNRESOLVED"}):
            raise ChampionComparisonError("outcome status must be CLOSED, CASH, MARKED_OPEN, or UNRESOLVED")
        amounts = (self.gross_pnl, self.slippage, self.fees, self.taxes,
                   self.impact, self.financing, self.other_costs)
        if self.outcome_status == "UNRESOLVED":
            if any(value is not None for value in amounts) or self.mark_source_sha256 is not None:
                raise ChampionComparisonError("unresolved outcomes cannot carry invented P&L or mark evidence")
        else:
            if any(value is None or not math.isfinite(value) for value in amounts):
                raise ChampionComparisonError("resolved P&L and cost components must be finite")
            if any(value < 0 for value in amounts[1:] if value is not None):
                raise ChampionComparisonError("cost components must be non-negative")
        if self.outcome_status == "CASH" and any(value != 0 for value in amounts if value is not None):
            raise ChampionComparisonError("cash sessions must record zero P&L and costs")
        if self.outcome_status == "MARKED_OPEN":
            if (not isinstance(self.mark_source_sha256, str) or len(self.mark_source_sha256) != 64
                    or any(char not in "0123456789abcdef" for char in self.mark_source_sha256)):
                raise ChampionComparisonError("open positions require a mark source SHA-256")
        elif self.mark_source_sha256 is not None:
            raise ChampionComparisonError("mark source is only valid for marked-open positions")
        for name, digest in (("ledger", self.ledger_source_sha256),
                             ("cost schedule", self.cost_schedule_sha256),
                             ("market snapshot", self.market_snapshot_sha256),
                             ("refusal rules", self.refusal_rules_sha256)):
            if (not isinstance(digest, str) or len(digest) != 64
                    or any(char not in "0123456789abcdef" for char in digest)):
                raise ChampionComparisonError(f"{name} source must carry lowercase SHA-256")

    @property
    def net_pnl(self) -> float | None:
        if self.outcome_status == "UNRESOLVED":
            return None
        assert self.gross_pnl is not None
        assert self.slippage is not None
        assert self.fees is not None
        assert self.taxes is not None
        assert self.impact is not None
        assert self.financing is not None
        assert self.other_costs is not None
        return (self.gross_pnl - self.slippage - self.fees - self.taxes - self.impact
                - self.financing - self.other_costs)

    @property
    def net_return(self) -> float | None:
        pnl = self.net_pnl
        return None if pnl is None else pnl / self.allocated_capital


@dataclass(frozen=True)
class ComparisonSession:
    session: date
    champion: CostedPnl
    challengers: Mapping[str, CostedPnl]


@dataclass(frozen=True)
class ChallengerResult:
    strategy_id: str
    mean_net_return: float | None
    mean_delta_vs_champion: float | None


@dataclass(frozen=True)
class ChampionChallengerReport:
    champion_id: str
    challenger_ids: tuple[str, ...]
    sessions: int
    paired_sessions: int
    cash_session_counts: tuple[tuple[str, int], ...]
    unresolved_session_ids: tuple[str, ...]
    unresolved_by_strategy: tuple[tuple[str, int], ...]
    position_outcomes: tuple[tuple[str, str, str, str | None], ...]
    aligned_capital: bool
    candidate_results: tuple[ChallengerResult, ...]
    observed_best_net_delta: float | None
    familywise_p_value: float | None
    null_critical_value_95: float | None
    expected_block_length: float
    resamples: int
    minimum_sessions_met: bool
    promotion_allowed: bool
    status: str
    market_snapshot_by_session: tuple[tuple[str, str], ...]
    refusal_rules_sha256: str
    cost_schedule_sha256: str
    report_hash: str


def compare_champion_to_frozen_family(*, champion_id: str,
                                      challenger_ids: tuple[str, ...],
                                      expected_sessions: tuple[date, ...],
                                      rows: tuple[ComparisonSession, ...],
                                      expected_block_length: float,
                                      resamples: int = 5_000,
                                      seed: int = 0,
                                      minimum_sessions: int = 60) -> ChampionChallengerReport:
    """Test max challenger net-return improvement over a champion under paired block resampling.

    All strategies must have the exact same session denominator, allocated capital per
    session, and explicit itemized costs. Statistical signal is descriptive and never
    directly grants promotion.
    """
    if not champion_id.strip() or not challenger_ids or any(not item.strip() for item in challenger_ids):
        raise ChampionComparisonError("champion and frozen challenger IDs are required")
    if len(set(challenger_ids)) != len(challenger_ids) or champion_id in challenger_ids:
        raise ChampionComparisonError("candidate IDs must be unique and distinct from the champion")
    if len(expected_sessions) < 2 or tuple(sorted(set(expected_sessions))) != expected_sessions:
        raise ChampionComparisonError("expected sessions must be unique and chronological")
    if len(rows) != len(expected_sessions) or tuple(row.session for row in rows) != expected_sessions:
        raise ChampionComparisonError("comparison must include every expected session in order")
    if type(resamples) is not int or resamples < 200 or type(seed) is not int:
        raise ChampionComparisonError("at least 200 resamples and an integer seed are required")
    if type(minimum_sessions) is not int or minimum_sessions < 2:
        raise ChampionComparisonError("minimum_sessions must be at least two")
    if not math.isfinite(expected_block_length) or not 1 <= expected_block_length <= len(rows):
        raise ChampionComparisonError("expected block length must be between one and sample size")

    ordered_ids = tuple(sorted(challenger_ids))
    differences: list[list[float]] = []
    candidate_returns: dict[str, list[float | None]] = {candidate: [] for candidate in ordered_ids}
    capital_used: list[float] = []
    cost_hashes: set[str] = set()
    refusal_hashes: set[str] = set()
    market_snapshot_hashes: list[str] = []
    ledger_hashes: list[dict[str, object]] = []
    champion_series: list[float | None] = []
    challenger_series: dict[str, list[float | None]] = {candidate: [] for candidate in ordered_ids}
    unresolved_session_ids: list[str] = []
    unresolved_counts = {strategy_id: 0 for strategy_id in (champion_id, *ordered_ids)}
    cash_counts = {strategy_id: 0 for strategy_id in (champion_id, *ordered_ids)}
    position_outcomes: list[tuple[str, str, str, str | None]] = []
    for row in rows:
        if set(row.challengers) != set(ordered_ids):
            raise ChampionComparisonError("each session must cover the complete frozen challenger family")
        capital = row.champion.allocated_capital
        capital_used.append(capital)
        all_pnl = (row.champion, *row.challengers.values())
        pnl_by_strategy = {champion_id: row.champion,
                           **{candidate: row.challengers[candidate] for candidate in ordered_ids}}
        for strategy_id, pnl in pnl_by_strategy.items():
            position_outcomes.append((row.session.isoformat(), strategy_id,
                                      pnl.outcome_status, pnl.mark_source_sha256))
            if pnl.outcome_status == "UNRESOLVED":
                unresolved_counts[strategy_id] += 1
            elif pnl.outcome_status == "CASH":
                cash_counts[strategy_id] += 1
        session_snapshots = {pnl.market_snapshot_sha256 for pnl in all_pnl}
        if len(session_snapshots) != 1:
            raise ChampionComparisonError("all strategies must use the same market snapshot per session")
        market_snapshot_hashes.append(next(iter(session_snapshots)))
        session_refusal_hashes = {pnl.refusal_rules_sha256 for pnl in all_pnl}
        if len(session_refusal_hashes) != 1:
            raise ChampionComparisonError("all strategies must use identical refusal rules per session")
        refusal_hashes.update(session_refusal_hashes)
        session_cost_hashes = {pnl.cost_schedule_sha256 for pnl in all_pnl}
        if len(session_cost_hashes) != 1:
            raise ChampionComparisonError("all strategies must use the same cost schedule per session")
        cost_hashes.update(session_cost_hashes)
        ledger_hashes.append({"session": row.session.isoformat(),
                              "champion": row.champion.ledger_source_sha256,
                              **{candidate: row.challengers[candidate].ledger_source_sha256
                                 for candidate in ordered_ids}})
        for pnl in row.challengers.values():
            if pnl.allocated_capital != capital:
                raise ChampionComparisonError("champion and challengers must use equal capital each session")
        unresolved = any(pnl.net_return is None for pnl in all_pnl)
        if unresolved:
            unresolved_session_ids.append(row.session.isoformat())
            champion_series.append(None)
            for candidate in ordered_ids:
                candidate_returns[candidate].append(None)
                challenger_series[candidate].append(None)
            continue
        champion_return = row.champion.net_return
        assert champion_return is not None
        for candidate, pnl in row.challengers.items():
            candidate_return = pnl.net_return
            assert candidate_return is not None
            candidate_returns[candidate].append(candidate_return)
            challenger_series[candidate].append(candidate_return)
        champion_series.append(champion_return)
        row_differences: list[float] = []
        for candidate in ordered_ids:
            candidate_return = row.challengers[candidate].net_return
            assert candidate_return is not None
            row_differences.append(candidate_return - champion_return)
        differences.append(row_differences)

    if len(cost_hashes) != 1:
        raise ChampionComparisonError("comparison cohort must use one frozen cost schedule")
    if len(refusal_hashes) != 1:
        raise ChampionComparisonError("comparison cohort must use one frozen refusal-rules identity")

    paired_sessions = len(differences)
    means: np.ndarray | None = None
    observed_best: float | None = None
    p_value: float | None = None
    critical: float | None = None
    if paired_sessions >= 2 and expected_block_length <= paired_sessions:
        matrix = np.asarray(differences, dtype=float)
        means = matrix.mean(axis=0)
        observed_best = float(means.max())
        centered = matrix - means
        restart_probability = 1.0 / expected_block_length
        rng = np.random.default_rng(seed)
        maxima = np.empty(resamples, dtype=float)
        for sample_index in range(resamples):
            indices = np.empty(paired_sessions, dtype=np.int64)
            indices[0] = rng.integers(paired_sessions)
            for position in range(1, paired_sessions):
                indices[position] = (rng.integers(paired_sessions) if rng.random() < restart_probability
                                     else (indices[position - 1] + 1) % paired_sessions)
            maxima[sample_index] = float(centered[indices, :].mean(axis=0).max())
        p_value = float((1 + np.count_nonzero(maxima >= observed_best)) / (resamples + 1))
        critical = float(np.quantile(maxima, 0.95))
    results = tuple(ChallengerResult(candidate,
                                     (float(np.mean([value for value in candidate_returns[candidate]
                                                     if value is not None]))
                                      if paired_sessions else None),
                                     (float(means[index]) if means is not None else None))
                    for index, candidate in enumerate(ordered_ids))
    sessions_met = paired_sessions >= minimum_sessions
    if unresolved_session_ids:
        status = "INCOMPLETE_UNRESOLVED_POSITIONS"
    elif means is None:
        status = "INSUFFICIENT_PAIRED_SESSIONS"
    elif not sessions_met:
        status = "INSUFFICIENT_SESSIONS"
    else:
        status = ("FAMILYWISE_POSITIVE_NET_SIGNAL" if observed_best is not None
                  and observed_best > 0 and p_value is not None and p_value <= 0.05
                  else "NO_FAMILYWISE_CHALLENGER_IMPROVEMENT")
    payload = {"champion_id": champion_id, "challenger_ids": list(ordered_ids),
               "sessions": [item.isoformat() for item in expected_sessions],
               "paired_sessions": paired_sessions,
               "cash_session_counts": sorted(cash_counts.items()),
               "unresolved_session_ids": unresolved_session_ids,
               "unresolved_by_strategy": sorted(unresolved_counts.items()),
               "position_outcomes": position_outcomes,
               "aligned_capital": True, "capital_per_session": capital_used,
               "cost_schedule_hashes": sorted(cost_hashes),
               "market_snapshot_by_session": [
                   {"session": row.session.isoformat(), "sha256": digest}
                   for row, digest in zip(rows, market_snapshot_hashes, strict=True)
               ],
               "refusal_rules_sha256": next(iter(refusal_hashes)),
               "ledger_source_hashes": ledger_hashes,
               "champion_net_returns": champion_series,
               "challenger_net_returns": challenger_series,
               "candidate_results": [item.__dict__ for item in results],
               "observed_best_net_delta": observed_best,
               "familywise_p_value": p_value, "null_critical_value_95": critical,
               "expected_block_length": expected_block_length, "resamples": resamples,
               "seed": seed, "minimum_sessions": minimum_sessions,
               "minimum_sessions_met": sessions_met, "promotion_allowed": False,
               "status": status}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode()).hexdigest()
    return ChampionChallengerReport(champion_id, ordered_ids, len(rows), paired_sessions,
                                    tuple(sorted(cash_counts.items())), tuple(unresolved_session_ids),
                                    tuple(sorted(unresolved_counts.items())), tuple(position_outcomes),
                                    True, results, observed_best, p_value, critical,
                                    expected_block_length, resamples,
                                    sessions_met, False, status,
                                    tuple((row.session.isoformat(), digest)
                                          for row, digest in zip(rows, market_snapshot_hashes, strict=True)),
                                    next(iter(refusal_hashes)), next(iter(cost_hashes)), digest)
