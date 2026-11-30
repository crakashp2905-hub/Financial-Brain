"""Paired, cost-net baseline comparisons for strategy research.

This module analyses already frozen session-level paper/replay outputs. It does not
generate signals, provide market data, repair contaminated holdouts, or establish a
profitable strategy. Inference is paired by session and block-bootstrapped by time.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from datetime import date
from typing import Any, Iterable, Mapping

import numpy as np

BASELINE_ARMS = ("N2_BREAKOUT", "OPENING_RANGE", "RANDOM_MATCHED", "NO_TRADE")
REQUIRED_MANIFEST_HASHES = (
    "dataset_sha256", "candidate_sha256", "cost_schedule_sha256", "protocol_sha256",
)
REPORT_SCHEMA = "fb.matched_baseline_report.v1"


class MatchedBaselineError(ValueError):
    """Input cohorts cannot support a valid matched baseline comparison."""


@dataclass(frozen=True)
class SessionArmResult:
    session_id: str
    arm: str
    net_return_bps: float
    gross_exposure_inr_minutes: float
    trade_count: int
    asset_class: str = ""
    horizon: str = ""
    regime: str = ""
    cost_bucket: str = ""
    exposure_bucket: str = ""
    signal_availability: str = ""


def _valid_sha256(value: object) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(char in "0123456789abcdef" for char in value))


def _validate_manifest(manifest: Mapping[str, Any]) -> dict[str, Any]:
    clean = dict(manifest)
    for key in REQUIRED_MANIFEST_HASHES:
        if not _valid_sha256(clean.get(key)):
            raise MatchedBaselineError(f"manifest {key} must be lowercase SHA-256")
    if not isinstance(clean.get("universe_id"), str) or not clean["universe_id"].strip():
        raise MatchedBaselineError("manifest universe_id is required")
    basis = clean.get("capital_basis_inr")
    if (isinstance(basis, bool) or not isinstance(basis, (int, float))
            or not math.isfinite(basis) or basis <= 0):
        raise MatchedBaselineError("manifest capital_basis_inr must be finite and positive")
    if clean.get("return_basis") != "FIXED_CAPITAL_BPS":
        raise MatchedBaselineError("all arms must report bps on the same fixed capital basis")
    start, end = clean.get("period_start"), clean.get("period_end")
    if not isinstance(start, str) or not isinstance(end, str):
        raise MatchedBaselineError("manifest period bounds must be ISO dates")
    try:
        start_day, end_day = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError as exc:
        raise MatchedBaselineError("manifest period bounds must be ISO dates") from exc
    if start_day > end_day:
        raise MatchedBaselineError("manifest requires an ordered period_start/period_end")
    return clean


def _coerce_row(row: SessionArmResult | Mapping[str, Any]) -> SessionArmResult:
    try:
        result = row if isinstance(row, SessionArmResult) else SessionArmResult(
            session_id=row["session_id"], arm=row["arm"],
            net_return_bps=row["net_return_bps"],
            gross_exposure_inr_minutes=row["gross_exposure_inr_minutes"],
            trade_count=row["trade_count"],
            asset_class=row.get("asset_class", ""), horizon=row.get("horizon", ""),
            regime=row.get("regime", ""), cost_bucket=row.get("cost_bucket", ""),
            exposure_bucket=row.get("exposure_bucket", ""),
            signal_availability=row.get("signal_availability", ""),
        )
    except (KeyError, TypeError) as exc:
        raise MatchedBaselineError("each row requires session, arm, net return, exposure and trade count") from exc
    if not isinstance(result.session_id, str) or not result.session_id.strip():
        raise MatchedBaselineError("session_id is required")
    try:
        date.fromisoformat(result.session_id)
    except ValueError as exc:
        raise MatchedBaselineError("session_id must be an ISO market-session date") from exc
    if not isinstance(result.arm, str) or not result.arm.strip():
        raise MatchedBaselineError("arm is required")
    values = (result.net_return_bps, result.gross_exposure_inr_minutes)
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
           for v in values):
        raise MatchedBaselineError("net return and gross INR-minute exposure must be finite numbers")
    if result.gross_exposure_inr_minutes < 0:
        raise MatchedBaselineError("gross_exposure_inr_minutes cannot be negative")
    if isinstance(result.trade_count, bool) or not isinstance(result.trade_count, int) or result.trade_count < 0:
        raise MatchedBaselineError("trade_count must be a nonnegative integer")
    if result.arm == "NO_TRADE" and (result.net_return_bps != 0
                                     or result.gross_exposure_inr_minutes != 0
                                     or result.trade_count != 0):
        raise MatchedBaselineError("NO_TRADE must have zero return, exposure and trades")
    if result.trade_count == 0 and (result.net_return_bps != 0
                                    or result.gross_exposure_inr_minutes != 0):
        raise MatchedBaselineError("zero-trade sessions must carry zero return and exposure")
    if result.trade_count > 0 and result.gross_exposure_inr_minutes <= 0:
        raise MatchedBaselineError("traded sessions require positive gross INR-minute exposure")
    return result


def _block_bootstrap_mean(deltas: np.ndarray, *, draws: int, block_length: int,
                          rng: np.random.Generator) -> np.ndarray:
    n = len(deltas)
    if n < max(20, 2 * block_length):
        raise MatchedBaselineError(
            f"at least {max(20, 2 * block_length)} paired sessions are required for block inference")
    samples = np.empty(draws, dtype=float)
    blocks_needed = math.ceil(n / block_length)
    max_start = n - block_length
    for i in range(draws):
        pieces = [deltas[start:start + block_length]
                  for start in rng.integers(0, max_start + 1, size=blocks_needed)]
        samples[i] = np.concatenate(pieces)[:n].mean()
    return samples


def compare_matched_baselines(
    *, manifest: Mapping[str, Any], rows: Iterable[SessionArmResult | Mapping[str, Any]],
    candidate_arm: str = "FOUR_NODE", baseline_arms: tuple[str, ...] = BASELINE_ARMS,
    block_length: int = 5, bootstrap_draws: int = 5000, seed: int = 1729,
    random_exposure_tolerance: float = 0.05,
) -> dict[str, Any]:
    """Compare cost-net daily returns against four matched controls.

    The familywise 95% intervals use a Bonferroni adjustment across all controls.
    Rows with no trades are explicit zero-return session observations. The random
    control is accepted only when gross notional INR-minutes match the candidate
    within the declared tolerance. This does not match symbol, side, volatility or
    liquidity exposure.
    """
    frozen_manifest = _validate_manifest(manifest)
    if not isinstance(candidate_arm, str) or not candidate_arm.strip():
        raise MatchedBaselineError("candidate_arm is required")
    if (len(set(baseline_arms)) != len(baseline_arms) or candidate_arm in baseline_arms
            or set(baseline_arms) != set(BASELINE_ARMS)):
        raise MatchedBaselineError("exactly the N2, opening-range, random-matched and no-trade arms are required")
    if isinstance(block_length, bool) or not isinstance(block_length, int) or block_length < 1:
        raise MatchedBaselineError("block_length must be a positive integer")
    if isinstance(bootstrap_draws, bool) or not isinstance(bootstrap_draws, int) or bootstrap_draws < 1000:
        raise MatchedBaselineError("bootstrap_draws must be at least 1000")
    if not math.isfinite(random_exposure_tolerance) or not 0 <= random_exposure_tolerance <= 0.25:
        raise MatchedBaselineError("random exposure tolerance must be between 0 and 0.25")

    expected_arms = {candidate_arm, *baseline_arms}
    indexed: dict[tuple[str, str], SessionArmResult] = {}
    sessions: set[str] = set()
    for raw in rows:
        row = _coerce_row(raw)
        if row.arm not in expected_arms:
            raise MatchedBaselineError(f"unexpected arm {row.arm!r}")
        key = (row.session_id, row.arm)
        if key in indexed:
            raise MatchedBaselineError(f"duplicate session/arm row: {key}")
        indexed[key] = row
        sessions.add(row.session_id)
    ordered_sessions = sorted(sessions)
    if len(ordered_sessions) < max(20, 2 * block_length):
        raise MatchedBaselineError("too few paired sessions for dependence-aware inference")
    if any(not frozen_manifest["period_start"] <= session <= frozen_manifest["period_end"]
           for session in ordered_sessions):
        raise MatchedBaselineError("session observations fall outside the frozen manifest period")
    missing = [(session, arm) for session in ordered_sessions for arm in expected_arms
               if (session, arm) not in indexed]
    if missing:
        raise MatchedBaselineError(f"all arms must be present for every session; first missing={missing[0]}")

    candidate = [indexed[(session, candidate_arm)] for session in ordered_sessions]
    random_arm = [indexed[(session, "RANDOM_MATCHED")] for session in ordered_sessions]
    for session, selected, random in zip(ordered_sessions, candidate, random_arm, strict=True):
        allowance = max(1e-9, selected.gross_exposure_inr_minutes * random_exposure_tolerance)
        if abs(selected.gross_exposure_inr_minutes - random.gross_exposure_inr_minutes) > allowance:
            raise MatchedBaselineError(f"random-entry exposure is unmatched on session {session}")

    canonical_rows = [
        {"session_id": session, "arm": arm,
         "net_return_bps": indexed[(session, arm)].net_return_bps,
         "gross_exposure_inr_minutes": indexed[(session, arm)].gross_exposure_inr_minutes,
         "trade_count": indexed[(session, arm)].trade_count}
        for session in ordered_sessions for arm in sorted(expected_arms)
    ]
    input_rows_sha256 = hashlib.sha256(
        json.dumps(canonical_rows, sort_keys=True, separators=(",", ":"), allow_nan=False)
        .encode("utf-8")
    ).hexdigest()

    rng = np.random.default_rng(seed)
    control_count = len(baseline_arms)
    alpha_tail = 0.05 / (2 * control_count)
    comparisons: dict[str, Any] = {}
    for arm in baseline_arms:
        control = [indexed[(session, arm)] for session in ordered_sessions]
        deltas = np.array([left.net_return_bps - right.net_return_bps
                           for left, right in zip(candidate, control, strict=True)], dtype=float)
        bootstrap = _block_bootstrap_mean(deltas, draws=bootstrap_draws,
                                          block_length=block_length, rng=rng)
        lower, upper = np.quantile(bootstrap, [alpha_tail, 1 - alpha_tail])
        comparisons[arm] = {
            "mean_incremental_net_bps_per_session": float(deltas.mean()),
            "total_incremental_net_bps": float(deltas.sum()),
            "familywise_95pct_block_bootstrap_ci_bps_per_session": [float(lower), float(upper)],
            "baseline_mean_net_bps_per_session": float(np.mean([r.net_return_bps for r in control])),
            "candidate_mean_net_bps_per_session": float(np.mean([r.net_return_bps for r in candidate])),
            "paired_sessions": len(ordered_sessions),
            "candidate_trade_count": sum(r.trade_count for r in candidate),
            "baseline_trade_count": sum(r.trade_count for r in control),
            "candidate_gross_exposure_inr_minutes": float(
                sum(r.gross_exposure_inr_minutes for r in candidate)),
            "baseline_gross_exposure_inr_minutes": float(
                sum(r.gross_exposure_inr_minutes for r in control)),
        }
    body = {
        "schema": REPORT_SCHEMA,
        "manifest": frozen_manifest,
        "input_rows_sha256": input_rows_sha256,
        "candidate_arm": candidate_arm,
        "baseline_arms": list(baseline_arms),
        "paired_sessions": len(ordered_sessions),
        "method": {
            "unit": "paired daily portfolio net return in basis points",
            "confidence": 0.95,
            "interval": "moving-block bootstrap with Bonferroni familywise adjustment",
            "block_length_sessions": block_length,
            "bootstrap_draws_per_control": bootstrap_draws,
            "seed": seed,
            "returns_must_be_net_of_all_declared_costs": True,
            "random_control_exposure_tolerance": random_exposure_tolerance,
            "promotional_or_profitability_claim": False,
        },
        "comparisons": comparisons,
        "scope": "Exploratory cohort report only; it does not repair a contaminated holdout or establish prospective edge.",
    }
    body["report_sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()
    return body


STRATIFICATION_DIMENSIONS = ("asset_class", "horizon", "regime", "cost_bucket",
                             "exposure_bucket", "signal_availability")


def compare_baseline_alpha_by_context(
    *, manifest: Mapping[str, Any], rows: Iterable[SessionArmResult | Mapping[str, Any]],
    candidate_arm: str, baseline_arm: str, block_length: int = 5,
    bootstrap_draws: int = 2000, seed: int = 2718,
) -> dict[str, Any]:
    """Compare paired net alpha across each required context dimension independently.

    All candidate and baseline rows must carry the same predeclared context labels per session.
    Confidence intervals are moving-block bootstraps with Bonferroni adjustment across every
    reported stratum. Thin strata fail closed rather than receiving an unstable estimate.
    """
    frozen_manifest = _validate_manifest(manifest)
    if not candidate_arm.strip() or not baseline_arm.strip() or candidate_arm == baseline_arm:
        raise MatchedBaselineError("distinct candidate and baseline arm IDs are required")
    if type(block_length) is not int or block_length < 1 or type(bootstrap_draws) is not int \
            or bootstrap_draws < 1000:
        raise MatchedBaselineError("block length must be positive and bootstrap draws at least 1000")
    indexed: dict[tuple[str, str], SessionArmResult] = {}
    for raw in rows:
        item = _coerce_row(raw)
        if item.arm not in {candidate_arm, baseline_arm}:
            raise MatchedBaselineError("stratified comparison accepts only the selected candidate and baseline")
        if any(not getattr(item, field).strip() for field in STRATIFICATION_DIMENSIONS):
            raise MatchedBaselineError("each arm row requires asset, horizon, regime, cost, exposure, and availability labels")
        key = (item.session_id, item.arm)
        if key in indexed:
            raise MatchedBaselineError(f"duplicate session/arm row: {key}")
        indexed[key] = item
    sessions = sorted({session for session, _ in indexed})
    if len(sessions) < max(20, 2 * block_length):
        raise MatchedBaselineError("too few paired sessions for stratified block inference")
    if any(not frozen_manifest["period_start"] <= session <= frozen_manifest["period_end"]
           for session in sessions):
        raise MatchedBaselineError("stratified session observations fall outside manifest period")
    missing = [(day, arm) for day in sessions for arm in (candidate_arm, baseline_arm)
               if (day, arm) not in indexed]
    if missing:
        raise MatchedBaselineError(f"candidate/baseline rows must pair every session; first missing={missing[0]}")
    for day in sessions:
        left, right = indexed[(day, candidate_arm)], indexed[(day, baseline_arm)]
        if any(getattr(left, field) != getattr(right, field) for field in STRATIFICATION_DIMENSIONS):
            raise MatchedBaselineError(f"stratification context is not matched for session {day}")

    strata: dict[str, dict[str, list[str]]] = {}
    for field in STRATIFICATION_DIMENSIONS:
        for day in sessions:
            level = getattr(indexed[(day, candidate_arm)], field)
            strata.setdefault(field, {}).setdefault(level, []).append(day)
    stratum_count = sum(len(levels) for levels in strata.values())
    alpha_tail = 0.05 / (2 * stratum_count)
    rng = np.random.default_rng(seed)
    reports: dict[str, dict[str, Any]] = {}
    canonical: list[dict[str, str | float]] = []
    for field, levels in sorted(strata.items()):
        reports[field] = {}
        for level, days in sorted(levels.items()):
            if len(days) < max(20, 2 * block_length):
                raise MatchedBaselineError(f"stratum {field}={level!r} has too few paired sessions")
            deltas = np.array([
                indexed[(day, candidate_arm)].net_return_bps - indexed[(day, baseline_arm)].net_return_bps
                for day in days
            ], dtype=float)
            boot = _block_bootstrap_mean(deltas, draws=bootstrap_draws,
                                         block_length=block_length, rng=rng)
            lower, upper = np.quantile(boot, [alpha_tail, 1 - alpha_tail])
            reports[field][level] = {
                "paired_sessions": len(days),
                "mean_incremental_net_bps_per_session": float(deltas.mean()),
                "familywise_adjusted_ci_bps_per_session": [float(lower), float(upper)],
                "candidate_trade_count": sum(indexed[(day, candidate_arm)].trade_count for day in days),
                "baseline_trade_count": sum(indexed[(day, baseline_arm)].trade_count for day in days),
                "candidate_exposure_inr_minutes": float(sum(
                    indexed[(day, candidate_arm)].gross_exposure_inr_minutes for day in days)),
                "baseline_exposure_inr_minutes": float(sum(
                    indexed[(day, baseline_arm)].gross_exposure_inr_minutes for day in days)),
            }
            canonical.extend({"session_id": day, "dimension": field, "level": level,
                              "candidate_net_bps": indexed[(day, candidate_arm)].net_return_bps,
                              "baseline_net_bps": indexed[(day, baseline_arm)].net_return_bps}
                             for day in days)
    rows_hash = hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":"),
                                          allow_nan=False).encode()).hexdigest()
    report = {
        "schema": "fb.stratified_baseline_alpha_report.v1", "manifest": frozen_manifest,
        "candidate_arm": candidate_arm, "baseline_arm": baseline_arm,
        "stratification_dimensions": list(STRATIFICATION_DIMENSIONS),
        "paired_sessions": len(sessions), "strata_count": stratum_count,
        "input_rows_sha256": rows_hash,
        "method": {"returns": "paired net bps per common-capital session",
                   "inference": "moving-block bootstrap with Bonferroni familywise intervals",
                   "block_length_sessions": block_length, "draws_per_stratum": bootstrap_draws,
                   "seed": seed, "profitability_claim": False},
        "comparisons": reports,
    }
    report["report_sha256"] = hashlib.sha256(
        json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return report
