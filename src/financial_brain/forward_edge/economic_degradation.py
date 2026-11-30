"""Forward economic-health monitoring and paper-champion deallocation decisions.

This module operates on one net-excess observation per completed session. It does
not turn overlapping intraday bars into independent evidence or claim that a
caller-provided initial success receipt is externally authenticated.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Sequence

from .champion_governance import ChampionGovernanceStore, ChampionState


class EconomicDegradationError(ValueError):
    """Invalid or insufficiently identified economic-monitor input."""


@dataclass(frozen=True, slots=True)
class SessionNetExcess:
    session_id: str
    session_date: str
    net_excess_bps: float


@dataclass(frozen=True, slots=True)
class EconomicDegradationPolicy:
    """Frozen monitor settings; callers must version and hash the policy."""

    min_sessions: int
    hac_lags: int
    confidence_z: float
    minimum_acceptable_excess_bps: float = 0.0

    def __post_init__(self) -> None:
        if type(self.min_sessions) is not int or self.min_sessions < 3:
            raise EconomicDegradationError("minimum independent sessions must be at least three")
        if type(self.hac_lags) is not int or not 0 <= self.hac_lags < self.min_sessions:
            raise EconomicDegradationError("HAC lag count must be nonnegative and below min_sessions")
        if (isinstance(self.confidence_z, bool) or not isinstance(self.confidence_z, (int, float))
                or not math.isfinite(self.confidence_z) or self.confidence_z <= 0):
            raise EconomicDegradationError("confidence multiplier must be finite and positive")
        if (isinstance(self.minimum_acceptable_excess_bps, bool)
                or not isinstance(self.minimum_acceptable_excess_bps, (int, float))
                or not math.isfinite(self.minimum_acceptable_excess_bps)):
            raise EconomicDegradationError("minimum acceptable excess must be finite")

    def body(self) -> dict[str, int | float]:
        return {
            "min_sessions": self.min_sessions,
            "hac_lags": self.hac_lags,
            "confidence_z": self.confidence_z,
            "minimum_acceptable_excess_bps": self.minimum_acceptable_excess_bps,
        }

    def sha256(self) -> str:
        payload = json.dumps(self.body(), sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True, slots=True)
class EconomicDegradationDecision:
    strategy_id: str
    model_sha256: str
    status: str
    action: str
    reason: str
    observations_count: int
    mean_net_excess_bps: float | None
    standard_error_bps: float | None
    lower_bound_bps: float | None
    upper_bound_bps: float | None
    policy_sha256: str
    observations_sha256: str
    initial_success_receipt_sha256: str | None
    report_sha256: str


def _hac_standard_error(values: Sequence[float], lags: int) -> float:
    """Newey-West standard error of the per-session mean with Bartlett weights."""
    n = len(values)
    mean = math.fsum(values) / n
    centered = [value - mean for value in values]
    long_run_variance = math.fsum(value * value for value in centered) / n
    for lag in range(1, lags + 1):
        covariance = math.fsum(centered[i] * centered[i - lag]
                               for i in range(lag, n)) / n
        bartlett_weight = 1.0 - lag / (lags + 1.0)
        long_run_variance += 2.0 * bartlett_weight * covariance
    return math.sqrt(max(long_run_variance, 0.0) / n)


def evaluate_economic_degradation(
    *,
    strategy_id: str,
    model_sha256: str,
    initial_success_receipt_sha256: str | None,
    observations: Sequence[SessionNetExcess],
    policy: EconomicDegradationPolicy,
) -> EconomicDegradationDecision:
    """Evaluate a forward window and recommend retain, restrict, or deallocate.

    `DEALLOCATE` is returned only when the upper HAC confidence bound is at or
    below the preregistered minimum acceptable net excess. An inconclusive window
    is `RESTRICT_ALLOCATION`; it is never treated as evidence of continued edge.
    The function itself cannot change a paper champion or submit any order.
    """
    if not isinstance(strategy_id, str) or not strategy_id.strip():
        raise EconomicDegradationError("strategy ID is required")
    if (not isinstance(model_sha256, str) or len(model_sha256) != 64
            or any(c not in "0123456789abcdef" for c in model_sha256)):
        raise EconomicDegradationError("model hash must be lowercase SHA-256")
    if initial_success_receipt_sha256 is not None and (
        len(initial_success_receipt_sha256) != 64
        or any(c not in "0123456789abcdef" for c in initial_success_receipt_sha256)
    ):
        raise EconomicDegradationError("initial-success receipt must be lowercase SHA-256")
    rows = list(observations)
    normalized: list[dict[str, str | float]] = []
    seen_ids: set[str] = set()
    seen_dates: set[date] = set()
    ordered: list[tuple[date, SessionNetExcess]] = []
    for row in rows:
        if not isinstance(row, SessionNetExcess):
            raise EconomicDegradationError("observations must be SessionNetExcess records")
        if not isinstance(row.session_id, str) or not row.session_id.strip():
            raise EconomicDegradationError("session ID is required")
        if row.session_id in seen_ids:
            raise EconomicDegradationError("duplicate session ID")
        try:
            session_date = date.fromisoformat(row.session_date)
        except (TypeError, ValueError) as exc:
            raise EconomicDegradationError("session_date must be an ISO calendar date") from exc
        if session_date.isoformat() != row.session_date or session_date in seen_dates:
            raise EconomicDegradationError("session dates must be unique ISO calendar dates")
        if (isinstance(row.net_excess_bps, bool)
                or not isinstance(row.net_excess_bps, (int, float))
                or not math.isfinite(row.net_excess_bps)):
            raise EconomicDegradationError("net excess must be finite basis points")
        seen_ids.add(row.session_id)
        seen_dates.add(session_date)
        ordered.append((session_date, row))
    ordered.sort(key=lambda pair: pair[0])
    normalized = [
        {"session_id": row.session_id, "session_date": day.isoformat(),
         "net_excess_bps": float(row.net_excess_bps)}
        for day, row in ordered
    ]
    observations_bytes = json.dumps(normalized, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode("utf-8")
    observations_sha = hashlib.sha256(observations_bytes).hexdigest()

    if initial_success_receipt_sha256 is None:
        return _decision(
            status="NOT_ACTIVE", action="NO_CHANGE",
            reason="No prior success receipt is supplied; forward degradation monitoring is not active.",
            strategy_id=strategy_id, count=len(ordered), mean=None, se=None, lower=None, upper=None,
            model_sha256=model_sha256,
            policy=policy, observations_sha=observations_sha,
            initial_receipt=None,
        )
    if len(ordered) < policy.min_sessions:
        return _decision(
            status="INSUFFICIENT_EVIDENCE", action="RESTRICT_ALLOCATION",
            reason="Forward session count is below the preregistered minimum.",
            strategy_id=strategy_id, count=len(ordered), mean=None, se=None, lower=None, upper=None,
            model_sha256=model_sha256,
            policy=policy, observations_sha=observations_sha,
            initial_receipt=initial_success_receipt_sha256,
        )

    values = [float(row.net_excess_bps) for _, row in ordered]
    mean = math.fsum(values) / len(values)
    standard_error = _hac_standard_error(values, policy.hac_lags)
    lower = mean - policy.confidence_z * standard_error
    upper = mean + policy.confidence_z * standard_error
    threshold = policy.minimum_acceptable_excess_bps
    if upper <= threshold:
        status, action = "DEGRADED", "DEALLOCATE"
        reason = "The forward net-excess upper confidence bound is at or below the frozen minimum."
    elif lower > threshold:
        status, action = "HEALTHY", "RETAIN"
        reason = "The forward net-excess lower confidence bound clears the frozen minimum."
    else:
        status, action = "INCONCLUSIVE", "RESTRICT_ALLOCATION"
        reason = "The forward confidence interval does not establish continued positive net excess."
    return _decision(
        status=status, action=action, reason=reason, count=len(ordered),
        strategy_id=strategy_id,
        model_sha256=model_sha256,
        mean=mean, se=standard_error, lower=lower, upper=upper, policy=policy,
        observations_sha=observations_sha,
        initial_receipt=initial_success_receipt_sha256,
    )


def apply_economic_degradation_rollback(
    store: ChampionGovernanceStore,
    decision: EconomicDegradationDecision,
    *,
    transition_id: str,
    now: datetime,
    active_paper_order_ids: tuple[str, ...] = (),
    unknown_paper_order_ids: tuple[str, ...] = (),
) -> ChampionState:
    """Enter durable paper SAFE_HOLD only for a hash-bound DEALLOCATE decision."""
    if not isinstance(decision, EconomicDegradationDecision):
        raise EconomicDegradationError("typed economic degradation decision is required")
    if decision.action != "DEALLOCATE" or decision.status != "DEGRADED":
        raise EconomicDegradationError("rollback requires a DEGRADED/DEALLOCATE decision")
    if decision.report_sha256 != _decision_hash(decision):
        raise EconomicDegradationError("degradation decision hash is invalid")
    current = store.state()
    if (decision.strategy_id != current.policy.strategy_id
            or decision.model_sha256 != current.policy.model_sha256):
        raise EconomicDegradationError("degradation decision does not match the active paper champion")
    if now.tzinfo is None:
        raise EconomicDegradationError("rollback time must be timezone-aware")
    return store.automatic_rollback(
        transition_id=transition_id,
        trigger="NET_VALUE_DEGRADATION",
        now=now,
        active_order_count=len(active_paper_order_ids) + len(unknown_paper_order_ids),
        unknown_order_count=len(unknown_paper_order_ids),
        active_paper_order_ids=active_paper_order_ids,
        unknown_paper_order_ids=unknown_paper_order_ids,
        evidence_manifest_sha256=decision.report_sha256,
    )


def _decision(*, strategy_id: str, model_sha256: str, status: str, action: str, reason: str, count: int,
              mean: float | None, se: float | None, lower: float | None,
              upper: float | None, policy: EconomicDegradationPolicy,
              observations_sha: str, initial_receipt: str | None) -> EconomicDegradationDecision:
    body = {
        "schema": "fb.forward_edge.economic_degradation.v1",
        "strategy_id": strategy_id, "model_sha256": model_sha256,
        "status": status, "action": action, "reason": reason,
        "observations_count": count, "mean_net_excess_bps": mean,
        "standard_error_bps": se, "lower_bound_bps": lower,
        "upper_bound_bps": upper, "policy_sha256": policy.sha256(),
        "observations_sha256": observations_sha,
        "initial_success_receipt_sha256": initial_receipt,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                        allow_nan=False).encode("utf-8")).hexdigest()
    return EconomicDegradationDecision(
        strategy_id, model_sha256, status, action, reason, count, mean, se, lower, upper,
        policy.sha256(), observations_sha, initial_receipt, digest,
    )


def _decision_hash(decision: EconomicDegradationDecision) -> str:
    body = {
        "schema": "fb.forward_edge.economic_degradation.v1",
        "strategy_id": decision.strategy_id,
        "model_sha256": decision.model_sha256,
        "status": decision.status, "action": decision.action,
        "reason": decision.reason, "observations_count": decision.observations_count,
        "mean_net_excess_bps": decision.mean_net_excess_bps,
        "standard_error_bps": decision.standard_error_bps,
        "lower_bound_bps": decision.lower_bound_bps,
        "upper_bound_bps": decision.upper_bound_bps,
        "policy_sha256": decision.policy_sha256,
        "observations_sha256": decision.observations_sha256,
        "initial_success_receipt_sha256": decision.initial_success_receipt_sha256,
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()
