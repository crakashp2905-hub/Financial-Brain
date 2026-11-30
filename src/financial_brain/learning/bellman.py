"""Deterministic tabular Bellman operators for small offline-RL contract fixtures.

These operators are mathematical primitives only. They do not estimate market rewards,
support OPE, or authorize policy selection from Financial-Brain data.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping


class BellmanError(ValueError):
    """Invalid finite-state Bellman input."""


@dataclass(frozen=True, slots=True)
class Transition:
    state: str
    action: str
    reward: float
    next_state: str | None
    terminal: bool

    def __post_init__(self) -> None:
        if not self.state.strip() or not self.action.strip():
            raise BellmanError("state and action identities are required")
        if not math.isfinite(self.reward):
            raise BellmanError("reward must be finite")
        if self.terminal and self.next_state is not None:
            raise BellmanError("terminal transition cannot bootstrap from a next state")
        if not self.terminal and (self.next_state is None or not self.next_state.strip()):
            raise BellmanError("nonterminal transition requires next_state")


@dataclass(frozen=True, slots=True)
class FQETransition:
    """One logged transition over a compact tuple of categorical state bins."""

    state: tuple[int, ...]
    action: str
    reward: float
    next_state: tuple[int, ...] | None
    terminal: bool

    def __post_init__(self) -> None:
        if (not isinstance(self.state, tuple) or not 1 <= len(self.state) <= 8
                or any(type(value) is not int or value < 0 for value in self.state)):
            raise BellmanError("FQE state must contain 1..8 nonnegative integer bins")
        if not isinstance(self.action, str) or not self.action.strip():
            raise BellmanError("FQE action identity is required")
        if isinstance(self.reward, bool) or not isinstance(self.reward, (int, float)) \
                or not math.isfinite(self.reward):
            raise BellmanError("FQE reward must be finite")
        if self.terminal:
            if self.next_state is not None:
                raise BellmanError("terminal FQE transition cannot have a next state")
        elif (not isinstance(self.next_state, tuple) or len(self.next_state) != len(self.state)
              or any(type(value) is not int or value < 0 for value in self.next_state)):
            raise BellmanError("nonterminal FQE transition requires same-width nonnegative state bins")


def fitted_q_evaluation(
    rows: tuple[FQETransition, ...], *, policy: Mapping[tuple[int, ...], str],
    gamma: float, iterations: int = 20,
) -> dict[tuple[tuple[int, ...], str], float]:
    """Evaluate a fixed deterministic policy with tabular fitted-Q backups.

    The state tuples are an explicit low-dimensional discretization and actions are
    finite strings. Unlike FQI, targets follow ``policy`` at the next state instead
    of maximizing over actions. A policy action absent from logged support fails
    closed; this primitive does not extrapolate into unseen state/action pairs.
    """
    if not rows or type(iterations) is not int or iterations < 1:
        raise BellmanError("FQE requires transitions and positive iteration count")
    if not 0 <= gamma <= 1 or not math.isfinite(gamma):
        raise BellmanError("discount gamma must be finite and in [0, 1]")
    widths = {len(row.state) for row in rows}
    if len(widths) != 1:
        raise BellmanError("FQE state dimensions must be consistent")
    if not policy or any(not isinstance(state, tuple) or not isinstance(action, str)
                         or not action.strip() for state, action in policy.items()):
        raise BellmanError("FQE policy must map states to nonempty finite action names")
    keys = {(row.state, row.action) for row in rows}
    states = {row.state for row in rows}
    states.update(row.next_state for row in rows if row.next_state is not None)
    missing_states = sorted(state for state in states if state not in policy)
    if missing_states:
        raise BellmanError("FQE policy is missing a logged or successor state")
    unsupported = sorted((state, policy[state]) for state in states
                         if (state, policy[state]) not in keys)
    if unsupported:
        raise BellmanError("FQE policy selects actions outside logged support")

    grouped: dict[tuple[tuple[int, ...], str], list[FQETransition]] = {
        key: [] for key in keys
    }
    for row in rows:
        grouped[(row.state, row.action)].append(row)
    q = {key: 0.0 for key in keys}
    for _ in range(iterations):
        updated: dict[tuple[tuple[int, ...], str], float] = {}
        for key, transitions in grouped.items():
            targets = []
            for row in transitions:
                value = row.reward
                if not row.terminal:
                    assert row.next_state is not None
                    value += gamma * q[(row.next_state, policy[row.next_state])]
                targets.append(value)
            updated[key] = sum(targets) / len(targets)
        q = updated
    return q


def target(transition: Transition, q_values: Mapping[tuple[str, str], float], *,
           gamma: float) -> float:
    """Return r for terminal rows, otherwise r + gamma * max_a Q(s',a)."""
    if not 0 <= gamma <= 1 or not math.isfinite(gamma):
        raise BellmanError("discount gamma must be finite and in [0, 1]")
    if transition.terminal:
        return transition.reward
    assert transition.next_state is not None
    next_values = [value for (state, _), value in q_values.items() if state == transition.next_state]
    if not next_values:
        raise BellmanError("nonterminal next state has no supported action values")
    if any(not math.isfinite(value) for value in next_values):
        raise BellmanError("Q-values must be finite")
    return transition.reward + gamma * max(next_values)


def fitted_q_iteration(rows: tuple[Transition, ...], *, gamma: float, iterations: int = 1) -> dict[tuple[str, str], float]:
    """Deterministic batch tabular FQI over logged (state, action) pairs only.

    Repeated state-action observations are averaged. No unseen actions are invented and
    no statistical or market-validity claim is made by this small reference operator.
    """
    if not rows or iterations < 1:
        raise BellmanError("non-empty transitions and positive iteration count are required")
    keys = sorted({(row.state, row.action) for row in rows})
    q: dict[tuple[str, str], float] = {key: 0.0 for key in keys}
    grouped: dict[tuple[str, str], list[Transition]] = {key: [] for key in keys}
    for row in rows:
        grouped[(row.state, row.action)].append(row)
    for _ in range(iterations):
        updated: dict[tuple[str, str], float] = {}
        for key in keys:
            values = [target(row, q, gamma=gamma) for row in grouped[key]]
            updated[key] = sum(values) / len(values)
        q = updated
    return q


def conservative_q_values(q_values: Mapping[tuple[str, str], float],
                          supported_actions: Mapping[str, frozenset[str]], *,
                          penalty: float) -> dict[tuple[str, str], float]:
    """Penalize unsupported state/action estimates; never promote unsupported Q values.

    This is a simple CQL-style tabular screening operator, not a fitted CQL objective.
    It performs no gradient update and should not be described as full Conservative Q-Learning.
    """
    if not math.isfinite(penalty) or penalty < 0:
        raise BellmanError("conservative penalty must be finite and non-negative")
    output: dict[tuple[str, str], float] = {}
    for (state, action), value in q_values.items():
        if not math.isfinite(value):
            raise BellmanError("Q-values must be finite")
        support = supported_actions.get(state, frozenset())
        output[(state, action)] = value if action in support else value - penalty
    return output


__all__ = [
    "BellmanError", "FQETransition", "Transition", "conservative_q_values",
    "fitted_q_evaluation", "fitted_q_iteration", "target",
]
