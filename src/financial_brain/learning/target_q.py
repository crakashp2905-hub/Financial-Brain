"""Stable tabular target-Q updates over immutable contiguous logged sequences.

Reference math only. It cannot generate fills, infer unseen-action rewards, or
authorize a learned trading policy.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any


class TargetQError(ValueError):
    """Invalid replay sequence, support, numerical update or checkpoint."""


@dataclass(frozen=True, slots=True)
class QReplayStep:
    episode_id: str
    sequence: int
    state_id: str
    action: str
    reward: float
    next_state_id: str | None
    next_eligible_actions: tuple[str, ...]
    terminal: bool
    transition_sha256: str

    def __post_init__(self) -> None:
        for field in ("episode_id", "state_id", "action"):
            if not isinstance(getattr(self, field), str) or not getattr(self, field).strip():
                raise TargetQError(f"{field} is required")
        if type(self.sequence) is not int or self.sequence < 0:
            raise TargetQError("replay sequence must be a non-negative integer")
        if isinstance(self.reward, bool) or not isinstance(self.reward, (int, float)) or not math.isfinite(self.reward):
            raise TargetQError("reward must be finite")
        if type(self.terminal) is not bool:
            raise TargetQError("terminal must be boolean")
        if self.terminal:
            if self.next_state_id is not None or self.next_eligible_actions:
                raise TargetQError("terminal replay step cannot bootstrap")
        elif (not isinstance(self.next_state_id, str) or not self.next_state_id.strip()
              or not self.next_eligible_actions
              or len(set(self.next_eligible_actions)) != len(self.next_eligible_actions)
              or any(not action.strip() for action in self.next_eligible_actions)):
            raise TargetQError("nonterminal step needs explicit next state and unique eligible actions")
        if (not isinstance(self.transition_sha256, str) or len(self.transition_sha256) != 64
                or any(ch not in "0123456789abcdef" for ch in self.transition_sha256)):
            raise TargetQError("transition evidence must be lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class TargetQConfig:
    gamma: float = 0.99
    learning_rate: float = 0.01
    huber_delta: float = 1.0
    polyak_tau: float = 0.05
    target_update_interval: int = 1
    max_abs_reward: float = 1_000_000.0
    max_abs_q: float = 1_000_000_000.0

    def __post_init__(self) -> None:
        if not math.isfinite(self.gamma) or not 0 <= self.gamma <= 1:
            raise TargetQError("gamma must be finite and in [0, 1]")
        for value, name in ((self.learning_rate, "learning_rate"), (self.huber_delta, "huber_delta"),
                            (self.max_abs_reward, "max_abs_reward"), (self.max_abs_q, "max_abs_q")):
            if not math.isfinite(value) or value <= 0:
                raise TargetQError(f"{name} must be finite and positive")
        if not math.isfinite(self.polyak_tau) or not 0 < self.polyak_tau <= 1:
            raise TargetQError("polyak_tau must be in (0, 1]")
        if type(self.target_update_interval) is not int or self.target_update_interval < 1:
            raise TargetQError("target update interval must be a positive integer")

    @property
    def sha256(self) -> str:
        return _hash({name: getattr(self, name) for name in self.__dataclass_fields__})


@dataclass(frozen=True, slots=True)
class TargetQUpdate:
    episode_id: str
    sequence: int
    target: float
    td_error: float
    huber_loss: float
    q_before: float
    q_after: float
    step_count: int


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                  allow_nan=False).encode()).hexdigest()


class TabularTargetQ:
    """Online/target Q tables with fail-closed logged support and JSON checkpoints."""

    def __init__(self, config: TargetQConfig = TargetQConfig(), *,
                 online: dict[tuple[str, str], float] | None = None,
                 target: dict[tuple[str, str], float] | None = None,
                 step_count: int = 0) -> None:
        self.config = config
        self.online = dict(online or {})
        self.target = dict(target if target is not None else self.online)
        self.step_count = step_count
        self._validate_tables()

    def _validate_tables(self) -> None:
        if type(self.step_count) is not int or self.step_count < 0:
            raise TargetQError("checkpoint step count must be non-negative")
        for table_name, table in (("online", self.online), ("target", self.target)):
            for key, value in table.items():
                if (not isinstance(key, tuple) or len(key) != 2
                        or any(not isinstance(part, str) or not part.strip() for part in key)):
                    raise TargetQError(f"{table_name} Q keys must be (state, action) identities")
                if (isinstance(value, bool) or not isinstance(value, (int, float))
                        or not math.isfinite(value) or abs(value) > self.config.max_abs_q):
                    raise TargetQError(f"{table_name} Q values must be finite and within configured bound")

    def update_sequence(self, steps: tuple[QReplayStep, ...]) -> tuple[TargetQUpdate, ...]:
        if not isinstance(steps, tuple) or not steps or any(not isinstance(row, QReplayStep) for row in steps):
            raise TargetQError("typed nonempty replay sequence is required")
        episode_ids = {row.episode_id for row in steps}
        if len(episode_ids) != 1:
            raise TargetQError("replay update cannot mix episodes")
        if any(right.sequence != left.sequence + 1 for left, right in zip(steps, steps[1:])):
            raise TargetQError("replay updates require contiguous chronological sequence numbers")
        if any(left.terminal or left.next_state_id != right.state_id
               for left, right in zip(steps, steps[1:])):
            raise TargetQError("replay states must link contiguously and cannot continue after terminal")
        if any(row.reward > self.config.max_abs_reward or abs(row.reward) > self.config.max_abs_reward
               for row in steps):
            raise TargetQError("replay reward exceeds frozen configured bound")
        updates: list[TargetQUpdate] = []
        for row in steps:
            if row.terminal:
                target_value = float(row.reward)
            else:
                assert row.next_state_id is not None
                keys = tuple((row.next_state_id, action) for action in row.next_eligible_actions)
                if any(key not in self.target for key in keys):
                    raise TargetQError("next-state target values are missing for eligible logged actions")
                target_value = float(row.reward) + self.config.gamma * max(self.target[key] for key in keys)
            key = (row.state_id, row.action)
            q_before = float(self.online.get(key, 0.0))
            error = q_before - target_value
            abs_error = abs(error)
            loss = (0.5 * error * error if abs_error <= self.config.huber_delta
                    else self.config.huber_delta * (abs_error - 0.5 * self.config.huber_delta))
            gradient = max(-self.config.huber_delta, min(self.config.huber_delta, error))
            q_after = q_before - self.config.learning_rate * gradient
            if not all(math.isfinite(value) for value in (target_value, error, loss, q_after)):
                raise TargetQError("non-finite Bellman target, loss, gradient or Q update")
            if abs(target_value) > self.config.max_abs_q or abs(q_after) > self.config.max_abs_q:
                raise TargetQError("Bellman target or updated Q exceeds configured bound")
            self.online[key] = q_after
            self.step_count += 1
            if self.step_count % self.config.target_update_interval == 0:
                self._polyak_update()
            updates.append(TargetQUpdate(row.episode_id, row.sequence, target_value, error, loss,
                                         q_before, q_after, self.step_count))
        return tuple(updates)

    def _polyak_update(self) -> None:
        tau = self.config.polyak_tau
        for key, online_value in self.online.items():
            old_target = self.target.get(key, 0.0)
            self.target[key] = (1.0 - tau) * old_target + tau * online_value

    def checkpoint(self) -> bytes:
        body = {
            "schema": "fb.learning.tabular_target_q_checkpoint.v1",
            "config_sha256": self.config.sha256,
            "step_count": self.step_count,
            "online": [[state, action, value] for (state, action), value in sorted(self.online.items())],
            "target": [[state, action, value] for (state, action), value in sorted(self.target.items())],
        }
        envelope = {"payload": body, "sha256": _hash(body)}
        return json.dumps(envelope, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()

    @classmethod
    def load_checkpoint(cls, payload: bytes, *, config: TargetQConfig = TargetQConfig()) -> "TabularTargetQ":
        try:
            envelope = json.loads(payload)
            body = envelope["payload"]
            if envelope["sha256"] != _hash(body):
                raise TargetQError("checkpoint hash mismatch")
            if body["schema"] != "fb.learning.tabular_target_q_checkpoint.v1":
                raise TargetQError("checkpoint schema is unsupported")
            if body["config_sha256"] != config.sha256:
                raise TargetQError("checkpoint config hash does not match the frozen learner")
            online = {(row[0], row[1]): row[2] for row in body["online"]}
            target = {(row[0], row[1]): row[2] for row in body["target"]}
            if len(online) != len(body["online"]) or len(target) != len(body["target"]):
                raise TargetQError("checkpoint contains duplicate state-action rows")
            return cls(config, online=online, target=target, step_count=body["step_count"])
        except TargetQError:
            raise
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise TargetQError("checkpoint payload is malformed") from exc


__all__ = ["QReplayStep", "TargetQConfig", "TargetQError", "TargetQUpdate", "TabularTargetQ"]
