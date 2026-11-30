"""Frozen, deterministic sensitivity-grid analysis for offline-RL diagnostics.

This module analyzes caller-supplied, already evaluated variants. It does not
run training or claim market performance; dataset and evaluation identities
must be supplied and remain bound to the preregistered plan.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Mapping


class OfflineRLSensitivityError(ValueError):
    """Invalid or incomplete offline-RL sensitivity plan/results."""


SENSITIVITY_DIMENSIONS = (
    "support_penalty",
    "expectile",
    "discount_factor",
    "reward_scale",
    "action_discretization",
    "transaction_cost_multiplier",
)


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                   allow_nan=False).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class OfflineRLSensitivityPlan:
    """Immutable full-factorial grid and data/evaluator provenance."""

    variants: tuple[tuple[tuple[str, float | int], ...], ...]
    dataset_sha256: str
    evaluator_sha256: str
    frozen_at_utc: str
    seed: int
    plan_sha256: str

    @classmethod
    def create(cls, *, levels: Mapping[str, tuple[float | int, ...]],
               dataset_sha256: str, evaluator_sha256: str,
               frozen_at_utc: str, seed: int) -> "OfflineRLSensitivityPlan":
        if set(levels) != set(SENSITIVITY_DIMENSIONS):
            raise OfflineRLSensitivityError("all six sensitivity dimensions must be specified exactly")
        if any(not isinstance(dataset, str) or len(dataset) != 64
               or any(ch not in "0123456789abcdef" for ch in dataset)
               for dataset in (dataset_sha256, evaluator_sha256)):
            raise OfflineRLSensitivityError("dataset and evaluator must be lowercase SHA-256 hashes")
        if not isinstance(frozen_at_utc, str) or not frozen_at_utc.endswith("Z"):
            raise OfflineRLSensitivityError("freeze timestamp must be explicit UTC ending in Z")
        if type(seed) is not int or seed < 0:
            raise OfflineRLSensitivityError("seed must be a nonnegative integer")
        normalized: dict[str, tuple[float | int, ...]] = {}
        for name in SENSITIVITY_DIMENSIONS:
            values = levels[name]
            if not isinstance(values, tuple) or not values:
                raise OfflineRLSensitivityError(f"{name} levels must be a nonempty tuple")
            if any(isinstance(value, bool) or not isinstance(value, (int, float))
                   or not math.isfinite(value) for value in values):
                raise OfflineRLSensitivityError(f"{name} values must be finite numbers")
            if len(set(values)) != len(values):
                raise OfflineRLSensitivityError(f"{name} levels must be unique")
            normalized[name] = values
        if any(not 0 < value < 1 for value in normalized["expectile"]):
            raise OfflineRLSensitivityError("expectile values must be in (0, 1)")
        if any(not 0 <= value <= 1 for value in normalized["discount_factor"]):
            raise OfflineRLSensitivityError("discount factors must be in [0, 1]")
        if any(value <= 0 for value in normalized["reward_scale"]):
            raise OfflineRLSensitivityError("reward scales must be positive")
        if any(value < 0 for value in normalized["support_penalty"]):
            raise OfflineRLSensitivityError("support penalties must be nonnegative")
        if any(value <= 0 for value in normalized["action_discretization"]):
            raise OfflineRLSensitivityError("action discretization values must be positive")
        if any(value < 0 for value in normalized["transaction_cost_multiplier"]):
            raise OfflineRLSensitivityError("transaction-cost multipliers must be nonnegative")

        variants: list[tuple[tuple[str, float | int], ...]] = [()]
        for name in SENSITIVITY_DIMENSIONS:
            variants = [variant + ((name, value),)
                        for variant in variants for value in normalized[name]]
        frozen_variants = tuple(variants)
        body = {"schema": "fb.learning.offline_rl_sensitivity_plan.v1",
                "variants": frozen_variants, "dataset_sha256": dataset_sha256,
                "evaluator_sha256": evaluator_sha256,
                "frozen_at_utc": frozen_at_utc, "seed": seed}
        return cls(frozen_variants, dataset_sha256, evaluator_sha256,
                   frozen_at_utc, seed, _canonical_sha256(body))


@dataclass(frozen=True, slots=True)
class SensitivityObservation:
    variant: tuple[tuple[str, float | int], ...]
    net_utility: float | None
    failure_reason: str | None = None


@dataclass(frozen=True, slots=True)
class OfflineRLSensitivityReport:
    plan_sha256: str
    completed_count: int
    failed_count: int
    axis_ranges: Mapping[str, Mapping[str, float | int | None]]
    observations_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False


def analyze_offline_rl_sensitivity(
    plan: OfflineRLSensitivityPlan,
    observations: tuple[SensitivityObservation, ...],
) -> OfflineRLSensitivityReport:
    """Summarize main-effect ranges across an entire frozen grid; never rank/select."""
    if not isinstance(plan, OfflineRLSensitivityPlan):
        raise OfflineRLSensitivityError("frozen sensitivity plan is required")
    if not isinstance(observations, tuple):
        raise OfflineRLSensitivityError("results must be supplied as an immutable tuple")
    seen: set[tuple[tuple[str, float | int], ...]] = set()
    successful: dict[tuple[tuple[str, float | int], ...], float] = {}
    failures = 0
    for item in observations:
        if not isinstance(item, SensitivityObservation) or item.variant not in plan.variants:
            raise OfflineRLSensitivityError("result variant is outside the frozen plan")
        if item.variant in seen:
            raise OfflineRLSensitivityError("duplicate variant result")
        seen.add(item.variant)
        if item.net_utility is None:
            if not isinstance(item.failure_reason, str) or not item.failure_reason.strip():
                raise OfflineRLSensitivityError("failed variants require a reason")
            failures += 1
        else:
            if item.failure_reason is not None or isinstance(item.net_utility, bool) or not math.isfinite(item.net_utility):
                raise OfflineRLSensitivityError("successful net utility must be finite and have no failure reason")
            successful[item.variant] = item.net_utility
    if len(observations) != len(plan.variants):
        raise OfflineRLSensitivityError("one result, including failures, is required for every frozen variant")
    if seen != set(plan.variants):
        raise OfflineRLSensitivityError("results do not cover the complete frozen grid")

    ranges: dict[str, dict[str, float | int | None]] = {}
    for name in SENSITIVITY_DIMENSIONS:
        grouped: dict[float | int, list[float]] = {}
        for variant, utility in successful.items():
            level = dict(variant)[name]
            grouped.setdefault(level, []).append(utility)
        means = [math.fsum(values) / len(values) for values in grouped.values() if values]
        ranges[name] = {"low": min(means) if means else None,
                        "high": max(means) if means else None,
                        "range": max(means) - min(means) if means else None}
    serial = [{"variant": item.variant, "net_utility": item.net_utility,
               "failure_reason": item.failure_reason}
              for item in sorted(observations, key=lambda row: row.variant)]
    return OfflineRLSensitivityReport(plan.plan_sha256, len(successful), failures,
                                      ranges, _canonical_sha256(serial))


__all__ = ["OfflineRLSensitivityError", "OfflineRLSensitivityPlan",
           "OfflineRLSensitivityReport", "SENSITIVITY_DIMENSIONS",
           "SensitivityObservation", "analyze_offline_rl_sensitivity"]
