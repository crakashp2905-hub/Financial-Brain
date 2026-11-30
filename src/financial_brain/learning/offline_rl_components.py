"""Separate deterministic tabular value, policy, target, support and optimizer types."""
from __future__ import annotations

import math
import random
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

StateAction = tuple[str, str]


class OfflineRLComponentError(ValueError):
    """Invalid tabular offline-RL component or optimizer state."""


def _table(values: Mapping[StateAction, float], name: str) -> Mapping[StateAction, float]:
    copied = dict(values)
    for key, value in copied.items():
        if (not isinstance(key, tuple) or len(key) != 2
                or any(not isinstance(part, str) or not part.strip() for part in key)):
            raise OfflineRLComponentError(f"{name} keys must be nonempty state/action tuples")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise OfflineRLComponentError(f"{name} values must be finite numbers")
    return MappingProxyType(copied)


@dataclass(frozen=True, slots=True)
class ValueFunction:
    values: Mapping[StateAction, float]

    def __post_init__(self) -> None:
        object.__setattr__(self, "values", _table(self.values, "value function"))

    def value(self, state: str, action: str) -> float:
        try:
            return self.values[(state, action)]
        except KeyError as exc:
            raise OfflineRLComponentError("value requested outside fitted state/action domain") from exc


@dataclass(frozen=True, slots=True)
class TargetValueFunction:
    values: Mapping[StateAction, float]
    source_step: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "values", _table(self.values, "target value function"))
        if type(self.source_step) is not int or self.source_step < 0:
            raise OfflineRLComponentError("target source step must be non-negative")


@dataclass(frozen=True, slots=True)
class ActionSupport:
    actions_by_state: Mapping[str, frozenset[str]]

    def __post_init__(self) -> None:
        copied = dict(self.actions_by_state)
        if not copied or any(not isinstance(state, str) or not state.strip() for state in copied):
            raise OfflineRLComponentError("support needs named states")
        if any(not isinstance(actions, frozenset) or not actions
               or any(not isinstance(action, str) or not action.strip() for action in actions)
               for actions in copied.values()):
            raise OfflineRLComponentError("each state needs a nonempty frozen action set")
        object.__setattr__(self, "actions_by_state", MappingProxyType(copied))

    def mask(self, state: str, actions: tuple[str, ...]) -> tuple[bool, ...]:
        support = self.actions_by_state.get(state, frozenset())
        return tuple(action in support for action in actions)


@dataclass(frozen=True, slots=True)
class Policy:
    probabilities: Mapping[str, Mapping[str, float]]
    support: ActionSupport

    def __post_init__(self) -> None:
        copied: dict[str, Mapping[str, float]] = {}
        for state, distribution in self.probabilities.items():
            values = dict(distribution)
            if state not in self.support.actions_by_state or set(values) != self.support.actions_by_state[state]:
                raise OfflineRLComponentError("policy must cover exactly its declared supported actions")
            if any(not math.isfinite(value) or value < 0 or value > 1 for value in values.values()):
                raise OfflineRLComponentError("policy probabilities must be finite in [0, 1]")
            if not math.isclose(math.fsum(values.values()), 1.0, rel_tol=0, abs_tol=1e-9):
                raise OfflineRLComponentError("policy probabilities must sum to one")
            copied[state] = MappingProxyType(values)
        object.__setattr__(self, "probabilities", MappingProxyType(copied))


@dataclass(frozen=True, slots=True)
class GradientBatch:
    values: Mapping[StateAction, float]
    model_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "values", _table(self.values, "gradient"))
        if (not isinstance(self.model_sha256, str) or len(self.model_sha256) != 64
                or any(ch not in "0123456789abcdef" for ch in self.model_sha256)):
            raise OfflineRLComponentError("gradient model SHA-256 is required")


@dataclass(frozen=True, slots=True)
class AdamConfig:
    learning_rate: float = 1e-3
    beta1: float = 0.9
    beta2: float = 0.999
    epsilon: float = 1e-8
    max_global_norm: float = 10.0

    def __post_init__(self) -> None:
        if not math.isfinite(self.learning_rate) or self.learning_rate <= 0:
            raise OfflineRLComponentError("learning rate must be finite and positive")
        if any(not math.isfinite(value) or not 0 <= value < 1 for value in (self.beta1, self.beta2)):
            raise OfflineRLComponentError("Adam beta values must be in [0, 1)")
        if not math.isfinite(self.epsilon) or self.epsilon <= 0:
            raise OfflineRLComponentError("Adam epsilon must be finite and positive")
        if not math.isfinite(self.max_global_norm) or self.max_global_norm <= 0:
            raise OfflineRLComponentError("gradient norm bound must be finite and positive")


@dataclass(frozen=True, slots=True)
class AdamState:
    first_moment: Mapping[StateAction, float]
    second_moment: Mapping[StateAction, float]
    step: int = 0

    def __post_init__(self) -> None:
        first = _table(self.first_moment, "Adam first moment")
        second = _table(self.second_moment, "Adam second moment")
        if set(first) != set(second) or any(value < 0 for value in second.values()):
            raise OfflineRLComponentError("Adam moment keys must match and second moments be non-negative")
        if type(self.step) is not int or self.step < 0:
            raise OfflineRLComponentError("Adam step must be a non-negative integer")
        object.__setattr__(self, "first_moment", first)
        object.__setattr__(self, "second_moment", second)


def seeded_parameters(keys: tuple[StateAction, ...], *, seed: int,
                      low: float = -0.01, high: float = 0.01) -> Mapping[StateAction, float]:
    if type(seed) is not int or seed < 0:
        raise OfflineRLComponentError("deterministic initialization seed must be non-negative")
    if not math.isfinite(low) or not math.isfinite(high) or low >= high:
        raise OfflineRLComponentError("initialization bounds must be finite and increasing")
    if not keys or len(set(keys)) != len(keys):
        raise OfflineRLComponentError("unique initialization keys are required")
    rng = random.Random(seed)
    ordered = sorted(keys)
    return MappingProxyType({key: rng.uniform(low, high) for key in ordered})


def adam_step(parameters: Mapping[StateAction, float], gradient: GradientBatch, *,
              state: AdamState, config: AdamConfig = AdamConfig()) -> tuple[Mapping[StateAction, float], AdamState]:
    """Apply deterministic globally clipped Adam update and return immutable state."""
    params = dict(_table(parameters, "parameters"))
    if not isinstance(gradient, GradientBatch) or set(params) != set(gradient.values):
        raise OfflineRLComponentError("typed gradient keys must exactly match parameter keys")
    if not isinstance(state, AdamState) or state.step and set(state.first_moment) != set(params):
        raise OfflineRLComponentError("optimizer state must match parameters")
    norm = math.sqrt(math.fsum(value * value for value in gradient.values.values()))
    if not math.isfinite(norm):
        raise OfflineRLComponentError("gradient norm must be finite")
    scale = min(1.0, config.max_global_norm / norm) if norm else 1.0
    step = state.step + 1
    first: dict[StateAction, float] = {}
    second: dict[StateAction, float] = {}
    updated: dict[StateAction, float] = {}
    for key, parameter in params.items():
        grad = gradient.values[key] * scale
        m = config.beta1 * state.first_moment.get(key, 0.0) + (1.0 - config.beta1) * grad
        v = config.beta2 * state.second_moment.get(key, 0.0) + (1.0 - config.beta2) * grad * grad
        m_hat = m / (1.0 - config.beta1 ** step)
        v_hat = v / (1.0 - config.beta2 ** step)
        value = parameter - config.learning_rate * m_hat / (math.sqrt(v_hat) + config.epsilon)
        if not all(math.isfinite(item) for item in (grad, m, v, value)):
            raise OfflineRLComponentError("Adam update produced non-finite state")
        first[key], second[key], updated[key] = m, v, value
    return MappingProxyType(updated), AdamState(first, second, step)


__all__ = ["ActionSupport", "AdamConfig", "AdamState", "GradientBatch", "OfflineRLComponentError",
           "Policy", "TargetValueFunction", "ValueFunction", "adam_step", "seeded_parameters"]
