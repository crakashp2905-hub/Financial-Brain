"""Episode-bootstrap Q uncertainty and a fail-closed lower-bound eligibility gate."""
from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping


class QUncertaintyError(ValueError):
    """Invalid Q ensemble evidence, support, bootstrap or eligibility threshold."""


@dataclass(frozen=True, slots=True)
class BootstrapQObservation:
    episode_id: str
    state: str
    action: str
    net_q_estimate: float
    costs_reconciled: bool
    evidence_sha256: str
    horizon_sessions: int

    def __post_init__(self) -> None:
        for field in ("episode_id", "state", "action"):
            if not isinstance(getattr(self, field), str) or not getattr(self, field).strip():
                raise QUncertaintyError(f"{field} is required")
        if not isinstance(self.net_q_estimate, (int, float)) or isinstance(self.net_q_estimate, bool) \
                or not math.isfinite(self.net_q_estimate):
            raise QUncertaintyError("net Q estimate must be finite")
        if type(self.costs_reconciled) is not bool:
            raise QUncertaintyError("cost reconciliation flag must be boolean")
        if (not isinstance(self.evidence_sha256, str) or len(self.evidence_sha256) != 64
                or any(ch not in "0123456789abcdef" for ch in self.evidence_sha256)):
            raise QUncertaintyError("evidence hash must be lowercase SHA-256")
        if type(self.horizon_sessions) is not int or self.horizon_sessions < 1:
            raise QUncertaintyError("holding horizon must be a positive session count")


@dataclass(frozen=True, slots=True)
class QUncertaintyEstimate:
    state: str
    action: str
    mean_net_q: float
    lower_bound: float | None
    upper_bound: float | None
    independent_episode_count: int
    costs_reconciled: bool
    action_supported: bool
    capital_eligible: bool


@dataclass(frozen=True, slots=True)
class QUncertaintyReport:
    estimates: Mapping[tuple[str, str], QUncertaintyEstimate]
    confidence_level: float
    minimum_independent_episodes: int
    resamples: int
    seed: int
    minimum_lower_bound: float
    input_evidence_sha256: tuple[str, ...]
    horizon_sessions: int
    action_support: Mapping[str, frozenset[str]]
    report_sha256: str
    promotion_authorized: bool = False


def _quantile(values: list[float], probability: float) -> float:
    ordered = sorted(values)
    position = probability * (len(ordered) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def bootstrap_q_uncertainty(*, observations: tuple[BootstrapQObservation, ...],
                            support: Mapping[str, frozenset[str]],
                            confidence_level: float = 0.95,
                            minimum_independent_episodes: int = 20,
                            resamples: int = 1000, seed: int = 0,
                            minimum_lower_bound: float = 0.0) -> QUncertaintyReport:
    """Bootstrap episode means; eligibility requires support, costs, sample, and lower-bound pass."""
    if not isinstance(observations, tuple) or not observations or any(
        not isinstance(row, BootstrapQObservation) for row in observations
    ):
        raise QUncertaintyError("typed nonempty bootstrap Q observations are required")
    if not math.isfinite(confidence_level) or not 0.5 < confidence_level < 1:
        raise QUncertaintyError("confidence level must be in (0.5, 1)")
    if type(minimum_independent_episodes) is not int or minimum_independent_episodes < 2:
        raise QUncertaintyError("minimum independent episodes must be at least two")
    if type(resamples) is not int or resamples < 100:
        raise QUncertaintyError("at least 100 bootstrap resamples are required")
    if type(seed) is not int or seed < 0:
        raise QUncertaintyError("seed must be a non-negative integer")
    if not math.isfinite(minimum_lower_bound):
        raise QUncertaintyError("minimum lower bound must be finite")
    if not support or any(not isinstance(state, str) or not state.strip()
                          or not isinstance(actions, frozenset) or not actions
                          for state, actions in support.items()):
        raise QUncertaintyError("explicit per-state frozen action support is required")
    if any(row.action not in support.get(row.state, frozenset()) for row in observations):
        raise QUncertaintyError("Q uncertainty input contains an action outside frozen support")
    horizons = {row.horizon_sessions for row in observations}
    if len(horizons) != 1:
        raise QUncertaintyError("all Q observations must use the same declared holding horizon")
    horizon_sessions = horizons.pop()

    grouped: dict[tuple[str, str], dict[str, list[float]]] = {}
    cost_flags: dict[tuple[str, str], list[bool]] = {}
    for row in observations:
        key = (row.state, row.action)
        grouped.setdefault(key, {}).setdefault(row.episode_id, []).append(float(row.net_q_estimate))
        cost_flags.setdefault(key, []).append(row.costs_reconciled)
    rng = random.Random(seed)
    result: dict[tuple[str, str], QUncertaintyEstimate] = {}
    for key, episodes in sorted(grouped.items()):
        episode_means = tuple(math.fsum(values) / len(values) for _, values in sorted(episodes.items()))
        mean = math.fsum(episode_means) / len(episode_means)
        reconciled = all(cost_flags[key])
        lower: float | None = None
        upper: float | None = None
        enough = len(episode_means) >= minimum_independent_episodes
        if enough:
            bootstrap_means = [math.fsum(rng.choice(episode_means) for _ in episode_means)
                               / len(episode_means) for _ in range(resamples)]
            alpha = (1.0 - confidence_level) / 2.0
            lower = _quantile(bootstrap_means, alpha)
            upper = _quantile(bootstrap_means, 1.0 - alpha)
        eligible = bool(enough and reconciled and lower is not None and lower > minimum_lower_bound)
        result[key] = QUncertaintyEstimate(key[0], key[1], mean, lower, upper,
                                           len(episode_means), reconciled, True, eligible)
    input_hashes = tuple(sorted(row.evidence_sha256 for row in observations))
    frozen_support = MappingProxyType({state: frozenset(actions)
                                       for state, actions in sorted(support.items())})
    body = {
        "schema": "fb.learning.q_episode_bootstrap_uncertainty.v1",
        "input_hashes": list(input_hashes),
        "horizon_sessions": horizon_sessions,
        "support": {state: sorted(actions) for state, actions in frozen_support.items()},
        "confidence_level": confidence_level,
        "minimum_independent_episodes": minimum_independent_episodes,
        "resamples": resamples, "seed": seed, "minimum_lower_bound": minimum_lower_bound,
        "estimates": [[state, action, value.mean_net_q, value.lower_bound, value.upper_bound,
                       value.independent_episode_count, value.costs_reconciled, value.capital_eligible]
                      for (state, action), value in sorted(result.items())],
        "promotion_authorized": False,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return QUncertaintyReport(MappingProxyType(result), confidence_level,
                              minimum_independent_episodes, resamples, seed,
                              minimum_lower_bound, input_hashes, horizon_sessions, frozen_support, digest)


def verify_q_uncertainty_report(report: QUncertaintyReport) -> bool:
    """Recompute the report receipt from immutable bootstrap outputs and provenance."""
    if not isinstance(report, QUncertaintyReport):
        return False
    body = {
        "schema": "fb.learning.q_episode_bootstrap_uncertainty.v1",
        "input_hashes": list(report.input_evidence_sha256),
        "horizon_sessions": report.horizon_sessions,
        "support": {state: sorted(actions) for state, actions in sorted(report.action_support.items())},
        "confidence_level": report.confidence_level,
        "minimum_independent_episodes": report.minimum_independent_episodes,
        "resamples": report.resamples, "seed": report.seed,
        "minimum_lower_bound": report.minimum_lower_bound,
        "estimates": [[state, action, value.mean_net_q, value.lower_bound, value.upper_bound,
                       value.independent_episode_count, value.costs_reconciled, value.capital_eligible]
                      for (state, action), value in sorted(report.estimates.items())],
        "promotion_authorized": False,
    }
    try:
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                          allow_nan=False).encode()).hexdigest()
    except (TypeError, ValueError):
        return False
    return digest == report.report_sha256


__all__ = ["BootstrapQObservation", "QUncertaintyError", "QUncertaintyEstimate",
           "QUncertaintyReport", "bootstrap_q_uncertainty", "verify_q_uncertainty_report"]
