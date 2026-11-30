"""Deterministic tabular Implicit Q-Learning primitives on logged transitions."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Mapping

from .risk_limit_freeze import (
    RiskLimitFreezeError, RiskLimitTrainingState, verify_risk_limit_training_state,
)


class IQLError(ValueError):
    """Invalid IQL dataset, hyperparameters, or extracted action support."""


@dataclass(frozen=True, slots=True)
class IQLTransition:
    state: str
    action: str
    reward: float
    next_state: str | None
    terminal: bool

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip() for value in (self.state, self.action)):
            raise IQLError("state and logged action identities are required")
        if isinstance(self.reward, bool) or not isinstance(self.reward, (int, float)) or not math.isfinite(self.reward):
            raise IQLError("reward must be finite")
        if type(self.terminal) is not bool:
            raise IQLError("terminal must be boolean")
        if self.terminal and self.next_state is not None:
            raise IQLError("terminal transition cannot bootstrap")
        if not self.terminal and (not isinstance(self.next_state, str) or not self.next_state.strip()):
            raise IQLError("nonterminal transition needs a next state")


@dataclass(frozen=True, slots=True)
class IQLReport:
    q_values: Mapping[tuple[str, str], float]
    state_values: Mapping[str, float]
    policy_probabilities: Mapping[str, Mapping[str, float]]
    logged_state_action_count: int
    iterations: int
    dataset_sha256: str
    report_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False
    risk_limit_state_sha256: str | None = None


def _expectile(values: tuple[float, ...], *, expectile: float, iterations: int = 256) -> float:
    """Solve the scalar expectile estimating equation by stable monotone bisection."""
    low, high = min(values), max(values)
    if low == high:
        return low
    for _ in range(iterations):
        middle = (low + high) / 2.0
        weighted_residual = sum(
            (expectile if value > middle else 1.0 - expectile) * (value - middle)
            for value in values
        )
        if weighted_residual > 0:
            low = middle
        else:
            high = middle
    return (low + high) / 2.0


def fit_tabular_iql(rows: tuple[IQLTransition, ...], *, gamma: float = 0.99,
                    expectile: float = 0.7, temperature: float = 3.0,
                    max_advantage_weight: float = 100.0,
                    max_abs_reward: float = 1_000_000.0,
                    iterations: int = 100,
                    risk_limit_training_state: RiskLimitTrainingState | None = None,
                    trusted_actor_public_keys: Mapping[str, bytes] | None = None) -> IQLReport:
    """Fit value/Q estimates and an advantage-weighted policy strictly on logged support."""
    if not isinstance(rows, tuple) or not rows or any(not isinstance(row, IQLTransition) for row in rows):
        raise IQLError("typed nonempty logged transition tuple is required")
    if not math.isfinite(gamma) or not 0 <= gamma <= 1:
        raise IQLError("gamma must be finite and in [0, 1]")
    if not math.isfinite(expectile) or not 0 < expectile < 1:
        raise IQLError("expectile must be finite and in (0, 1)")
    if not math.isfinite(temperature) or temperature <= 0:
        raise IQLError("advantage temperature must be finite and positive")
    if not math.isfinite(max_advantage_weight) or max_advantage_weight < 1:
        raise IQLError("maximum advantage weight must be finite and at least one")
    if not math.isfinite(max_abs_reward) or max_abs_reward <= 0:
        raise IQLError("maximum absolute reward must be finite and positive")
    if type(iterations) is not int or iterations < 1:
        raise IQLError("iterations must be a positive integer")
    risk_limit_state_sha256: str | None = None
    if risk_limit_training_state is not None:
        try:
            verify_risk_limit_training_state(
                risk_limit_training_state,
                trusted_actor_public_keys=trusted_actor_public_keys,
            )
        except RiskLimitFreezeError as exc:
            raise IQLError(f"risk-limit training state is not valid: {exc}") from exc
        risk_limit_body = {
            "training_id": risk_limit_training_state.training_id,
            "anchor_sha256": risk_limit_training_state.anchor_sha256,
            "initial_limits_sha256": risk_limit_training_state.initial_limits_sha256,
            "current_limits_sha256": risk_limit_training_state.current.sha256,
            "last_event_sha256": risk_limit_training_state.last_event_sha256,
            "event_count": len(risk_limit_training_state.events),
        }
        risk_limit_state_sha256 = hashlib.sha256(json.dumps(
            risk_limit_body, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()).hexdigest()

    grouped: dict[tuple[str, str], list[IQLTransition]] = {}
    actions_by_state: dict[str, set[str]] = {}
    states = {row.state for row in rows}
    for row in rows:
        if abs(row.reward) > max_abs_reward:
            raise IQLError("reward exceeds the frozen numerical bound")
        grouped.setdefault((row.state, row.action), []).append(row)
        actions_by_state.setdefault(row.state, set()).add(row.action)
        if row.next_state is not None:
            states.add(row.next_state)
    q: dict[tuple[str, str], float] = {key: 0.0 for key in grouped}
    values: dict[str, float] = {state: 0.0 for state in states}
    for _ in range(iterations):
        updated_q: dict[tuple[str, str], float] = {}
        for key, samples in grouped.items():
            targets = []
            for row in samples:
                bootstrap = 0.0
                if not row.terminal:
                    assert row.next_state is not None
                    bootstrap = gamma * values[row.next_state]
                targets.append(row.reward + bootstrap)
            updated_q[key] = math.fsum(targets) / len(targets)
        if any(not math.isfinite(value) for value in updated_q.values()):
            raise IQLError("Bellman Q target became non-finite")
        q = updated_q
        values = {
            state: _expectile(tuple(q[(state, action)] for action in sorted(actions)),
                              expectile=expectile)
            for state, actions in actions_by_state.items()
        }
        if any(not math.isfinite(value) for value in values.values()):
            raise IQLError("expectile state value became non-finite")

    probabilities: dict[str, dict[str, float]] = {}
    log_weight_cap = math.log(max_advantage_weight)
    for state, actions in sorted(actions_by_state.items()):
        ordered = tuple(sorted(actions))
        logits = tuple(min((q[(state, action)] - values[state]) / temperature,
                           log_weight_cap) for action in ordered)
        maximum = max(logits)
        weights = tuple(math.exp(max(-745.0, logit - maximum)) for logit in logits)
        denominator = math.fsum(weights)
        probabilities[state] = {action: weight / denominator
                                for action, weight in zip(ordered, weights, strict=True)}

    dataset_body = sorted(
        ({"state": row.state, "action": row.action, "reward": row.reward,
          "next_state": row.next_state, "terminal": row.terminal} for row in rows),
        key=lambda row: (row["state"], row["action"], row["next_state"] or "",
                         row["terminal"], row["reward"]),
    )
    dataset_hash = hashlib.sha256(json.dumps(dataset_body, sort_keys=True,
                                             separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    body = {
        "schema": "fb.learning.tabular_iql.v1", "dataset_sha256": dataset_hash,
        "gamma": gamma, "expectile": expectile, "temperature": temperature,
        "max_advantage_weight": max_advantage_weight, "max_abs_reward": max_abs_reward,
        "iterations": iterations,
        "q_values": [[state, action, value] for (state, action), value in sorted(q.items())],
        "state_values": dict(sorted(values.items())),
        "policy_probabilities": {state: dict(sorted(policy.items()))
                                  for state, policy in sorted(probabilities.items())},
        "logged_state_action_count": len(q), "research_only": True,
        "promotion_authorized": False,
        "risk_limit_state_sha256": risk_limit_state_sha256,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    if risk_limit_training_state is not None:
        try:
            verify_risk_limit_training_state(
                risk_limit_training_state,
                trusted_actor_public_keys=trusted_actor_public_keys,
            )
        except RiskLimitFreezeError as exc:
            raise IQLError(f"risk-limit training state changed during fitting: {exc}") from exc
    return IQLReport(q, values, probabilities, len(q), iterations, dataset_hash, digest,
                     risk_limit_state_sha256=risk_limit_state_sha256)


__all__ = ["IQLReport", "IQLError", "IQLTransition", "fit_tabular_iql"]
