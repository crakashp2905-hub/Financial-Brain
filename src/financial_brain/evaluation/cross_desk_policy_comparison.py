"""Matched after-cost comparison contract for cross-desk policy research.

The report consumes frozen paper outcomes; it does not train an RL policy,
authenticate caller evidence, authorize promotion, or prove market profitability.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
from typing import Any, Iterable, Mapping

import numpy as np


class CrossDeskPolicyComparisonError(ValueError):
    """Policy outcomes do not form one complete, comparable frozen cohort."""


POLICY_ARMS = (
    "CROSS_DESK_RL",
    "RISK_AWARE_ALLOCATION",
    "COST_AWARE_REBALANCE",
    "PASSIVE_REFERENCE",
)
_MANIFEST_KEYS = {
    "cohort_id", "period_start", "period_end", "expected_sessions",
    "capital_basis_inr", "market_data_sha256", "market_calendar_sha256",
    "cost_schedule_sha256", "risk_policy_sha256", "protocol_sha256",
}
_OUTCOMES = {"CLOSED", "CASH", "UNRESOLVED"}


@dataclass(frozen=True, slots=True)
class PolicySessionOutcome:
    session_id: str
    policy_id: str
    outcome: str
    gross_pnl_inr: Decimal | str | int
    execution_cost_inr: Decimal | str | int
    other_cost_inr: Decimal | str | int
    turnover_inr: Decimal | str | int
    trade_count: int
    market_snapshot_sha256: str
    decision_input_sha256: str
    outcome_source_sha256: str
    cost_schedule_sha256: str
    risk_policy_sha256: str
    protocol_sha256: str
    policy_sha256: str


@dataclass(frozen=True, slots=True)
class _NormalizedOutcome:
    session_id: str
    policy_id: str
    outcome: str
    gross_pnl_inr: Decimal
    execution_cost_inr: Decimal
    other_cost_inr: Decimal
    turnover_inr: Decimal
    trade_count: int
    market_snapshot_sha256: str
    decision_input_sha256: str
    outcome_source_sha256: str
    cost_schedule_sha256: str
    risk_policy_sha256: str
    protocol_sha256: str
    policy_sha256: str


def _digest(value: object, label: str) -> str:
    if (not isinstance(value, str) or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)):
        raise CrossDeskPolicyComparisonError(f"{label} must be lowercase SHA-256")
    return value


def _money(value: Decimal | str | int, label: str, *, nonnegative: bool = False) -> Decimal:
    if isinstance(value, bool):
        raise CrossDeskPolicyComparisonError(f"{label} must be a finite decimal INR amount")
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise CrossDeskPolicyComparisonError(f"{label} must be a finite decimal INR amount") from exc
    if not parsed.is_finite() or (nonnegative and parsed < 0):
        raise CrossDeskPolicyComparisonError(f"{label} must be finite and nonnegative")
    return parsed


def _manifest(raw: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, Mapping) or set(raw) != _MANIFEST_KEYS:
        raise CrossDeskPolicyComparisonError("manifest must contain exactly the versioned cohort fields")
    clean = dict(raw)
    if not isinstance(clean["cohort_id"], str) or not clean["cohort_id"].strip():
        raise CrossDeskPolicyComparisonError("cohort_id is required")
    sessions = clean["expected_sessions"]
    if not isinstance(sessions, list) or not sessions or any(not isinstance(x, str) for x in sessions):
        raise CrossDeskPolicyComparisonError("expected_sessions must be a nonempty ordered date list")
    try:
        parsed = tuple(date.fromisoformat(day) for day in sessions)
    except ValueError as exc:
        raise CrossDeskPolicyComparisonError("expected_sessions must contain ISO dates") from exc
    if parsed != tuple(sorted(set(parsed))):
        raise CrossDeskPolicyComparisonError("expected_sessions must be unique and chronological")
    if (clean["period_start"] != sessions[0] or clean["period_end"] != sessions[-1]):
        raise CrossDeskPolicyComparisonError("period bounds must match the frozen session cohort")
    clean["capital_basis_inr"] = _money(clean["capital_basis_inr"], "capital_basis_inr", nonnegative=True)
    if clean["capital_basis_inr"] <= 0:
        raise CrossDeskPolicyComparisonError("capital_basis_inr must be positive")
    for name in ("market_data_sha256", "market_calendar_sha256", "cost_schedule_sha256",
                 "risk_policy_sha256", "protocol_sha256"):
        _digest(clean[name], name)
    return clean


def _row(raw: PolicySessionOutcome | Mapping[str, Any]) -> _NormalizedOutcome:
    if isinstance(raw, PolicySessionOutcome):
        row = raw
    elif isinstance(raw, Mapping):
        required = set(PolicySessionOutcome.__dataclass_fields__)
        if set(raw) != required:
            raise CrossDeskPolicyComparisonError("each outcome row must have the exact versioned fields")
        try:
            row = PolicySessionOutcome(**raw)
        except TypeError as exc:
            raise CrossDeskPolicyComparisonError("outcome row is malformed") from exc
    else:
        raise CrossDeskPolicyComparisonError("outcome rows must use the typed contract or exact mappings")
    if not isinstance(row.session_id, str) or not isinstance(row.policy_id, str):
        raise CrossDeskPolicyComparisonError("session_id and policy_id must be strings")
    if row.policy_id not in POLICY_ARMS:
        raise CrossDeskPolicyComparisonError(f"unsupported policy arm {row.policy_id!r}")
    try:
        date.fromisoformat(row.session_id)
    except ValueError as exc:
        raise CrossDeskPolicyComparisonError("session_id must be an ISO session date") from exc
    if not isinstance(row.outcome, str) or row.outcome not in _OUTCOMES:
        raise CrossDeskPolicyComparisonError("outcome must be CLOSED, CASH or UNRESOLVED")
    for name in ("market_snapshot_sha256", "decision_input_sha256",
                 "outcome_source_sha256", "cost_schedule_sha256", "risk_policy_sha256",
                 "protocol_sha256", "policy_sha256"):
        _digest(getattr(row, name), name)
    gross = _money(row.gross_pnl_inr, "gross_pnl_inr")
    execution = _money(row.execution_cost_inr, "execution_cost_inr", nonnegative=True)
    other = _money(row.other_cost_inr, "other_cost_inr", nonnegative=True)
    turnover = _money(row.turnover_inr, "turnover_inr", nonnegative=True)
    if type(row.trade_count) is not int or row.trade_count < 0:
        raise CrossDeskPolicyComparisonError("trade_count must be a nonnegative integer")
    if row.outcome == "CASH" and any((gross, execution, other, turnover, row.trade_count)):
        raise CrossDeskPolicyComparisonError("CASH rows must explicitly carry zero P&L, cost and turnover")
    if row.outcome == "UNRESOLVED":
        raise CrossDeskPolicyComparisonError("unresolved outcomes block comparative inference")
    if row.trade_count > 0 and turnover <= 0:
        raise CrossDeskPolicyComparisonError("traded outcomes require positive INR turnover")
    return _NormalizedOutcome(
        row.session_id, row.policy_id, row.outcome, gross, execution, other, turnover,
        row.trade_count, row.market_snapshot_sha256, row.decision_input_sha256,
        row.outcome_source_sha256, row.cost_schedule_sha256, row.risk_policy_sha256,
        row.protocol_sha256, row.policy_sha256,
    )


def _stationary_interval(values: np.ndarray, *, draws: int, block_length: int,
                         seed: int, confidence: float) -> tuple[list[float] | None, str]:
    n = len(values)
    if n < max(20, 2 * block_length):
        return None, "INSUFFICIENT_PAIRED_SESSIONS_FOR_BLOCK_INFERENCE"
    rng = np.random.default_rng(seed)
    samples = np.empty(draws, dtype=float)
    restart_probability = 1.0 / block_length
    for draw in range(draws):
        indices = np.empty(n, dtype=np.int64)
        indices[0] = rng.integers(n)
        for index in range(1, n):
            indices[index] = (rng.integers(n) if rng.random() < restart_probability
                              else (indices[index - 1] + 1) % n)
        samples[draw] = float(values[indices].mean())
    # Three RL-vs-control comparisons use a Bonferroni simultaneous interval.
    alpha = (1.0 - confidence) / len(POLICY_ARMS[1:])
    interval = [float(np.quantile(samples, alpha / 2)),
                float(np.quantile(samples, 1.0 - alpha / 2))]
    return interval, "STATIONARY_BLOCK_BOOTSTRAP_BONFERRONI"


def compare_cross_desk_policies(
    *, manifest: Mapping[str, Any],
    outcomes: Iterable[PolicySessionOutcome | Mapping[str, Any]],
    block_length: int = 5,
    bootstrap_draws: int = 5000,
    seed: int = 20261201,
    confidence: float = 0.95,
) -> dict[str, Any]:
    """Compare RL, risk-aware, cost-aware, and passive arms on the same cohort.

    Costs are subtracted from gross INR P&L before fixed-capital returns are
    calculated. Every session/arm pair is required; missing or unresolved output
    blocks the report instead of silently changing the cohort.
    """
    frozen = _manifest(manifest)
    if (type(block_length) is not int or block_length < 1
            or type(bootstrap_draws) is not int or bootstrap_draws < 1000
            or isinstance(confidence, bool) or not isinstance(confidence, (int, float))
            or not math.isfinite(confidence) or not 0.90 <= confidence < 1
            or type(seed) is not int or seed < 0):
        raise CrossDeskPolicyComparisonError("inference settings are outside their valid ranges")
    rows = tuple(_row(raw) for raw in outcomes)
    expected_sessions = tuple(frozen["expected_sessions"])
    expected_keys = {(session, policy) for session in expected_sessions for policy in POLICY_ARMS}
    indexed: dict[tuple[str, str], _NormalizedOutcome] = {}
    for row in rows:
        key = (row.session_id, row.policy_id)
        if key in indexed:
            raise CrossDeskPolicyComparisonError(f"duplicate session/policy outcome {key}")
        indexed[key] = row
    if set(indexed) != expected_keys:
        missing = sorted(expected_keys - set(indexed))
        extra = sorted(set(indexed) - expected_keys)
        raise CrossDeskPolicyComparisonError(
            f"outcome matrix differs from the frozen cohort; missing={missing[:3]}, extra={extra[:3]}"
        )

    for session in expected_sessions:
        session_rows = [indexed[(session, arm)] for arm in POLICY_ARMS]
        if len({row.market_snapshot_sha256 for row in session_rows}) != 1:
            raise CrossDeskPolicyComparisonError("all arms must use the same market snapshot per session")
        for row in session_rows:
            if row.cost_schedule_sha256 != frozen["cost_schedule_sha256"]:
                raise CrossDeskPolicyComparisonError("every outcome must bind the frozen cost schedule")
            if row.risk_policy_sha256 != frozen["risk_policy_sha256"]:
                raise CrossDeskPolicyComparisonError("every outcome must bind the frozen risk policy")
            if row.protocol_sha256 != frozen["protocol_sha256"]:
                raise CrossDeskPolicyComparisonError("every outcome must bind the frozen evaluation protocol")
    policy_hashes: dict[str, str] = {}
    for policy in POLICY_ARMS:
        hashes = {indexed[(session, policy)].policy_sha256 for session in expected_sessions}
        if len(hashes) != 1:
            raise CrossDeskPolicyComparisonError("policy parameters must remain frozen across the cohort")
        policy_hashes[policy] = next(iter(hashes))

    capital = frozen["capital_basis_inr"]
    net_returns: dict[str, np.ndarray] = {}
    arm_reports: dict[str, dict[str, Any]] = {}
    for policy in POLICY_ARMS:
        policy_rows = [indexed[(session, policy)] for session in expected_sessions]
        pnl = [row.gross_pnl_inr - row.execution_cost_inr - row.other_cost_inr for row in policy_rows]
        returns = np.asarray([float(value / capital) for value in pnl], dtype=float)
        net_returns[policy] = returns
        cumulative = Decimal(0)
        peak = capital
        max_drawdown = Decimal(0)
        for value in pnl:
            cumulative += value
            equity = capital + cumulative
            peak = max(peak, equity)
            if peak > 0:
                max_drawdown = max(max_drawdown, (peak - equity) / peak)
        gross = sum((row.gross_pnl_inr for row in policy_rows), Decimal(0))
        execution = sum((row.execution_cost_inr for row in policy_rows), Decimal(0))
        other = sum((row.other_cost_inr for row in policy_rows), Decimal(0))
        turnover = sum((row.turnover_inr for row in policy_rows), Decimal(0))
        arm_reports[policy] = {
            "policy_sha256": policy_hashes[policy],
            "session_count": len(policy_rows),
            "cash_sessions": sum(row.outcome == "CASH" for row in policy_rows),
            "gross_pnl_inr": float(gross),
            "execution_cost_inr": float(execution),
            "other_cost_inr": float(other),
            "net_pnl_inr": float(sum(pnl, Decimal(0))),
            "net_return_on_fixed_capital": float(sum(pnl, Decimal(0)) / capital),
            "mean_session_net_return": float(returns.mean()),
            "session_return_volatility": float(returns.std(ddof=1)) if len(returns) > 1 else 0.0,
            "max_drawdown_on_fixed_capital": float(max_drawdown),
            "turnover_inr": float(turnover),
            "cost_bps_on_turnover": float((execution + other) * Decimal(10_000) / turnover)
            if turnover > 0 else 0.0,
            "trade_count": sum(row.trade_count for row in policy_rows),
        }

    comparisons = []
    for offset, baseline in enumerate(POLICY_ARMS[1:]):
        delta = net_returns["CROSS_DESK_RL"] - net_returns[baseline]
        interval, interval_method = _stationary_interval(
            delta, draws=bootstrap_draws, block_length=block_length,
            seed=seed + offset, confidence=float(confidence),
        )
        comparisons.append({
            "candidate": "CROSS_DESK_RL",
            "baseline": baseline,
            "paired_sessions": len(delta),
            "mean_paired_net_return_delta": float(delta.mean()),
            "simultaneous_confidence_interval": interval,
            "interval_method": interval_method,
            "lower_bound_above_zero": interval is not None and interval[0] > 0,
        })
    body: dict[str, Any] = {
        "schema": "fb.evaluation.cross_desk_policy_comparison.v1",
        "cohort_id": frozen["cohort_id"],
        "period_start": frozen["period_start"],
        "period_end": frozen["period_end"],
        "session_ids": expected_sessions,
        "capital_basis_inr": float(capital),
        "manifest_sha256": hashlib.sha256(json.dumps(
            {**frozen, "capital_basis_inr": str(capital)}, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest(),
        "policy_arms": arm_reports,
        "paired_comparisons": comparisons,
        "complete_matched_matrix": True,
        "promotion_allowed": False,
        "live_execution_authorized": False,
        "interpretation": "RESEARCH_COMPARISON_ONLY_NO_MARKET_EDGE_OR_PROMOTION_CLAIM",
        "limitations": [
            "Outcomes and source hashes are caller supplied and require independent ledger/source reconciliation.",
            "A complete synthetic cohort demonstrates interface behavior, not market efficacy.",
            "The function does not train or integrate an advanced cross-desk RL learner.",
            "Session dates and calendar identity are caller supplied; official calendar completeness is not authenticated.",
        ],
    }
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    return body


__all__ = [
    "POLICY_ARMS", "CrossDeskPolicyComparisonError", "PolicySessionOutcome",
    "compare_cross_desk_policies",
]
