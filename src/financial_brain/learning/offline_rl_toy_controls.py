"""Seeded zero-alpha and known-alpha controls for offline-learning pipelines.

Synthetic diagnostics only: generated paths are not market data or evidence of
strategy profitability. The signal is known ex ante to make leakage and
pipeline wiring checks reproducible.
"""
from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import dataclass


class ToyControlError(ValueError):
    """Invalid seeded toy-control configuration."""


@dataclass(frozen=True, slots=True)
class ToyControlRow:
    index: int
    signal: int
    realized_return: float


@dataclass(frozen=True, slots=True)
class ToyControlDataset:
    control: str
    seed: int
    expected_alpha_per_step: float
    rows: tuple[ToyControlRow, ...]
    dataset_sha256: str

    @property
    def signal_return_spread(self) -> float:
        """Mean return conditioned on +1 signal minus mean conditioned on -1."""
        positive = [row.realized_return for row in self.rows if row.signal == 1]
        negative = [row.realized_return for row in self.rows if row.signal == -1]
        if not positive or not negative:
            raise ToyControlError("both signal classes must be represented")
        return math.fsum(positive) / len(positive) - math.fsum(negative) / len(negative)


def seeded_toy_control(*, control: str, seed: int, observations: int,
                       alpha_per_step: float = 0.001,
                       innovation_std: float = 0.01) -> ToyControlDataset:
    """Generate a seeded null (zero alpha) or known-alpha signal/return panel."""
    if control not in {"ZERO_ALPHA_RANDOM_WALK", "KNOWN_ALPHA_SIGNAL"}:
        raise ToyControlError("control must be ZERO_ALPHA_RANDOM_WALK or KNOWN_ALPHA_SIGNAL")
    if type(seed) is not int or seed < 0 or type(observations) is not int or observations < 4:
        raise ToyControlError("seed must be nonnegative and at least four observations are required")
    if (isinstance(alpha_per_step, bool) or not math.isfinite(alpha_per_step)
            or alpha_per_step < 0 or isinstance(innovation_std, bool)
            or not math.isfinite(innovation_std) or innovation_std < 0):
        raise ToyControlError("alpha and innovation scale must be finite and nonnegative")
    alpha = alpha_per_step if control == "KNOWN_ALPHA_SIGNAL" else 0.0
    rng = random.Random(seed)
    explicit_rows: list[ToyControlRow] = []
    for index in range(observations):
        signal = 1 if rng.getrandbits(1) else -1
        realized = alpha * signal + rng.gauss(0.0, innovation_std)
        explicit_rows.append(ToyControlRow(index, signal, realized))
    frozen_rows = tuple(explicit_rows)
    body = {"schema": "fb.learning.seeded_toy_control.v1", "control": control,
            "seed": seed, "expected_alpha_per_step": alpha,
            "innovation_std": innovation_std,
            "rows": [[row.index, row.signal, row.realized_return] for row in frozen_rows]}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return ToyControlDataset(control, seed, alpha, frozen_rows, digest)


__all__ = ["ToyControlDataset", "ToyControlError", "ToyControlRow", "seeded_toy_control"]
