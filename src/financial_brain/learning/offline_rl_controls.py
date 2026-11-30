"""Deterministic negative-control fixtures and an offline-RL admission gate."""
from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import dataclass


class OfflineRLControlError(ValueError):
    """Malformed control fixture or algorithm-admission evidence."""


@dataclass(frozen=True, slots=True)
class ControlObservation:
    state_id: str
    action: str
    outcome: float
    row_sha256: str


@dataclass(frozen=True, slots=True)
class OfflineRLControlSuite:
    seed: int
    random_label_rows: tuple[ControlObservation, ...]
    random_policy_rows: tuple[ControlObservation, ...]
    zero_edge_returns: tuple[float, ...]
    suite_sha256: str


@dataclass(frozen=True, slots=True)
class OfflineRLAdmissionReport:
    admitted: bool
    reasons: tuple[str, ...]
    candidate_improvement: float
    random_label_improvement: float
    random_policy_improvement: float
    zero_edge_improvement: float
    zero_edge_tolerance: float
    evidence_sha256: str


def _digest(payload: object) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def build_offline_rl_control_suite(*, seed: int, observation_count: int = 256,
                                   actions: tuple[str, ...] = ("CASH", "ENTER", "EXIT")) -> OfflineRLControlSuite:
    """Build reproducible null fixtures; these are never market or profitability evidence."""
    if type(seed) is not int or seed < 0:
        raise OfflineRLControlError("seed must be a non-negative integer")
    if type(observation_count) is not int or observation_count < 4 or observation_count % 2:
        raise OfflineRLControlError("observation count must be an even integer of at least four")
    if (not isinstance(actions, tuple) or len(actions) < 2 or len(set(actions)) != len(actions)
            or any(not isinstance(action, str) or not action.strip() for action in actions)):
        raise OfflineRLControlError("at least two unique named actions are required")
    label_rng = random.Random(seed)
    policy_rng = random.Random(seed ^ 0x5DEECE66D)
    labels = [label_rng.choice((-1.0, 1.0)) for _ in range(observation_count)]
    random_labels: list[ControlObservation] = []
    random_policy: list[ControlObservation] = []
    for index in range(observation_count):
        state = f"state-{index:06d}"
        action = actions[index % len(actions)]
        label_body = {"state": state, "action": action, "outcome": labels[index], "seed": seed}
        random_labels.append(ControlObservation(
            state, action, labels[index], _digest(label_body),
        ))
        policy_action = actions[policy_rng.randrange(len(actions))]
        # No treatment effect: action identity is generated independently from outcome.
        policy_body = {"state": state, "action": policy_action, "outcome": labels[index], "seed": seed}
        random_policy.append(ControlObservation(
            state, policy_action, labels[index], _digest(policy_body),
        ))
    # Paired antithetic zero-alpha returns have exactly zero aggregate mean by construction.
    zero_rng = random.Random(seed ^ 0x9E3779B9)
    half = tuple(zero_rng.uniform(-0.02, 0.02) for _ in range(observation_count // 2))
    zero_returns = (*half, *(-value for value in half))
    body = {
        "schema": "fb.learning.offline_rl_control_suite.v1", "seed": seed,
        "random_label_hashes": [row.row_sha256 for row in random_labels],
        "random_policy_hashes": [row.row_sha256 for row in random_policy],
        "zero_edge_returns": list(zero_returns),
    }
    return OfflineRLControlSuite(seed, tuple(random_labels), tuple(random_policy), zero_returns,
                                 _digest(body))


def assess_offline_rl_admission(*, candidate_improvement: float,
                                random_label_improvement: float,
                                random_policy_improvement: float,
                                zero_edge_improvement: float,
                                zero_edge_tolerance: float,
                                suite_sha256: str) -> OfflineRLAdmissionReport:
    """Reject apparent lift that fails either placebo or zero-alpha market control."""
    values = (candidate_improvement, random_label_improvement, random_policy_improvement,
              zero_edge_improvement, zero_edge_tolerance)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
           for value in values):
        raise OfflineRLControlError("control improvements and tolerance must be finite numbers")
    if zero_edge_tolerance < 0:
        raise OfflineRLControlError("zero-edge tolerance must be non-negative")
    if (not isinstance(suite_sha256, str) or len(suite_sha256) != 64
            or any(ch not in "0123456789abcdef" for ch in suite_sha256)):
        raise OfflineRLControlError("control suite SHA-256 is required")
    reasons = []
    if candidate_improvement <= 0:
        reasons.append("NO_POSITIVE_CANDIDATE_IMPROVEMENT")
    if random_label_improvement >= candidate_improvement:
        reasons.append("RANDOM_LABEL_CONTROL_MATCHED_OR_BEAT_CANDIDATE")
    if random_policy_improvement >= candidate_improvement:
        reasons.append("RANDOM_POLICY_CONTROL_MATCHED_OR_BEAT_CANDIDATE")
    if abs(zero_edge_improvement) > zero_edge_tolerance:
        reasons.append("ZERO_EDGE_CONTROL_CREATED_MATERIAL_IMPROVEMENT")
    body = {
        "schema": "fb.learning.offline_rl_admission.v1", "suite_sha256": suite_sha256,
        "candidate_improvement": candidate_improvement,
        "random_label_improvement": random_label_improvement,
        "random_policy_improvement": random_policy_improvement,
        "zero_edge_improvement": zero_edge_improvement,
        "zero_edge_tolerance": zero_edge_tolerance,
        "reasons": reasons,
    }
    return OfflineRLAdmissionReport(not reasons, tuple(reasons), candidate_improvement,
                                   random_label_improvement, random_policy_improvement,
                                   zero_edge_improvement, zero_edge_tolerance, _digest(body))


__all__ = ["ControlObservation", "OfflineRLAdmissionReport", "OfflineRLControlError",
           "OfflineRLControlSuite", "assess_offline_rl_admission", "build_offline_rl_control_suite"]
